import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from openai import APIStatusError, AsyncOpenAI, Timeout
from pydantic import ValidationError

from app.backend import (
    LLMError,
    LLMOutputError,
    LLMTruncatedError,
    NotConfigured,
    T,
    TextDelta,
    ToolCall,
)
from app.config import Settings
from app.schemas import FetchedPage, SearchHit
from app.search import SearchService

log = logging.getLogger(__name__)
BUDGET = {
    "intent": (8192, 120),
    "route": (16384, 300),
    "revise": (16384, 300),
    "knowledge": (16384, 300),
    "knowledge_supplement": (16384, 300),
    "evidence_review": (16384, 300),
}


def _json_output_issue(exc: ValueError) -> str:
    if isinstance(exc, ValidationError):
        error_types = {
            error.get("type")
            for error in exc.errors(
                include_input=False, include_context=False, include_url=False
            )
        }
        issues: list[str] = []
        if "missing" in error_types:
            issues.append("缺少必填字段")
        if "extra_forbidden" in error_types:
            issues.append("包含未定义字段")
        if "literal_error" in error_types or "enum" in error_types:
            issues.append("字段取值不合法")
        if not issues:
            issues.append("字段类型、内容或长度不符合要求")
        return "JSON 实例校验失败：" + "、".join(issues[:3])
    if isinstance(exc, json.JSONDecodeError):
        return "JSON 语法无效，请检查引号、逗号和括号。"
    return "未找到 JSON 对象，请输出完整 JSON 实例。"


class RealBackend:
    def __init__(
        self, settings: Settings, client: Any = None, search: SearchService | None = None
    ) -> None:
        self.settings = settings
        self.client = client
        self.search_service = search

    def ensure_configured(self) -> None:
        if self.settings.missing:
            raise NotConfigured(
                "未配置模型，缺少："
                + "、".join(self.settings.missing)
                + "。请在 config/secrets.env 补齐后重启"
            )

    def redact(self, text: str) -> str:
        for secret in [
            self.settings.llm_api_key,
            self.settings.search_api_key,
            self.settings.anysearch_api_key,
            self.settings.tavily_api_key,
        ]:
            value = secret.get_secret_value()
            if value:
                text = text.replace(value, "[已隐藏]")
        return text[:350]

    async def stream_text(
        self,
        *,
        kind: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8192,
    ) -> AsyncIterator[TextDelta | ToolCall]:
        self.ensure_configured()
        if self.client is None:
            self.client = AsyncOpenAI(
                base_url=self.settings.llm_base_url,
                api_key=self.settings.llm_api_key.get_secret_value(),
                timeout=Timeout(300, connect=30),
            )
        kwargs: dict[str, Any] = dict(
            model=self.settings.llm_model,
            messages=[{"role": "system", "content": system}, *messages],
            stream=True,
            max_tokens=max_tokens,
        )
        if tools is not None:
            kwargs["tools"] = tools
        started = time.monotonic()
        stream = None
        try:
            stream = await self.client.chat.completions.create(**kwargs)
            calls: dict[int, ToolCall] = {}
            events_after_tool_call: list[TextDelta | int] = []
            saw_tool_call = False
            finish = None
            async for chunk in stream:
                if getattr(chunk, "usage", None):
                    log.info("模型 %s token=%s", kind, chunk.usage)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.delta.content:
                    delta = TextDelta(choice.delta.content)
                    if tools is None or not saw_tool_call:
                        yield delta
                    else:
                        events_after_tool_call.append(delta)
                for piece in choice.delta.tool_calls or []:
                    saw_tool_call = True
                    if piece.index not in calls:
                        calls[piece.index] = ToolCall("", "", "")
                        events_after_tool_call.append(piece.index)
                    call = calls[piece.index]
                    if piece.id:
                        call.id += piece.id
                    if piece.function:
                        call.name += piece.function.name or ""
                        call.arguments += piece.function.arguments or ""
                if choice.finish_reason:
                    finish = choice.finish_reason
            if finish == "length":
                raise LLMTruncatedError("模型输出达到长度上限")
            if finish not in ("stop", "tool_calls"):
                raise LLMError("模型回答被过滤" if finish == "content_filter" else "模型连接中断")
            if tools is None and finish != "stop":
                raise LLMError("最终轮没有完整结束")
            for event in events_after_tool_call:
                yield calls[event] if isinstance(event, int) else event
        except (LLMError, NotConfigured):
            raise
        except APIStatusError as exc:
            body = exc.body
            message = body.get("message", "服务拒绝请求") if isinstance(body, dict) else str(body)
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                message = body["error"].get("message", message)
            raise LLMError(self.redact(f"{kind}：HTTP {exc.status_code}，{message}")) from exc
        except Exception as exc:
            raise LLMError(f"{kind}：模型连接失败（{type(exc).__name__}）") from exc
        finally:
            if stream is not None:
                await stream.close()
            log.info("模型 %s 耗时 %.2fs", kind, time.monotonic() - started)

    async def complete_json(
        self,
        *,
        kind: str,
        system: str,
        user: str,
        schema: type[T],
        validate: Callable[[T], None] | None = None,
    ) -> T:
        tokens, seconds = BUDGET[kind]
        problem = ""
        last_issue = ""
        try:
            async with asyncio.timeout(seconds):
                for attempt in range(2):
                    text = ""
                    validating_result = False
                    try:
                        async for event in self.stream_text(
                            kind=kind,
                            system=system
                            + "\n以下 JSON Schema 是输出实例的格式约束。"
                            + "只输出符合约束的 JSON 对象实例，"
                            + "不要输出、复述或回显 Schema 定义（包括 $defs、properties 等）。"
                            + "Schema："
                            + json.dumps(schema.model_json_schema(), ensure_ascii=False),
                            messages=[{"role": "user", "content": user + problem}],
                            max_tokens=tokens,
                        ):
                            if isinstance(event, TextDelta):
                                text += event.text
                        start, end = text.find("{"), text.rfind("}")
                        if start < 0 or end < start:
                            raise ValueError("没有 JSON 对象")
                        result = schema.model_validate(json.loads(text[start : end + 1]))
                        if validate:
                            validating_result = True
                            validate(result)
                        return result
                    except LLMTruncatedError:
                        if attempt:
                            raise
                        tokens = min(tokens * 2, 32768)
                    except (ValueError, ValidationError) as exc:
                        if validating_result and not isinstance(exc, ValidationError):
                            last_issue = "结果未通过业务规则校验。"
                            feedback = str(exc)[:350]
                            if kind == "evidence_review":
                                last_issue = (
                                    "复核结果须覆盖全部输入 ID，且每个 ID 恰好一次；理由不能为空。"
                                )
                                feedback = last_issue
                        else:
                            last_issue = _json_output_issue(exc)
                            feedback = last_issue
                        problem = "\n上一次输出不合格：" + feedback + "请重写完整实例。"
                raise LLMOutputError(f"{kind} 输出不合格：{last_issue or '请检查 JSON 实例格式。'}")
        except TimeoutError as exc:
            raise LLMError(f"{kind}：超过 {seconds} 秒时长上限") from exc

    async def complete_text(
        self,
        *,
        kind: str,
        system: str,
        user: str,
        validate: Callable[[str], None] | None = None,
    ) -> str:
        _, seconds = BUDGET[kind]
        tokens = 16384
        try:
            async with asyncio.timeout(seconds):
                for attempt in range(2):
                    text = ""
                    try:
                        async for event in self.stream_text(
                            kind=kind,
                            system=system,
                            messages=[{"role": "user", "content": user}],
                            max_tokens=tokens,
                        ):
                            if isinstance(event, TextDelta):
                                text += event.text
                        if validate:
                            validate(text)
                        return text
                    except LLMTruncatedError:
                        if attempt:
                            raise
                        tokens = 32768
                    except ValueError as exc:
                        if attempt:
                            raise LLMOutputError(f"{kind} 输出不合格：{exc}") from exc
                        user += "\n请修复以下问题并重写：" + str(exc)
                raise LLMOutputError(f"{kind} 输出不合格")
        except TimeoutError as exc:
            raise LLMError(f"{kind}：超过 {seconds} 秒时长上限") from exc

    async def search(self, query: str, *, count: int = 5) -> list[SearchHit]:
        if self.search_service is None:
            self.search_service = SearchService(self.settings)
        return await self.search_service.search(query, count=count)

    async def fetch_page(self, url: str, *, follow_redirects: bool = True) -> FetchedPage:
        if self.search_service is None:
            self.search_service = SearchService(self.settings)
        return await self.search_service.fetch_page(url, follow_redirects=follow_redirects)

    async def close(self) -> None:
        if self.client:
            await self.client.close()
        if self.search_service:
            await self.search_service.close()
