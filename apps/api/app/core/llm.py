"""LLM 客户端工厂——共享 harness 基础设施(一处创建,处处复用)。

接缝中立:调用方只依赖 get_llm_client(),不直接 import anthropic。
当前内脏用 anthropic SDK 连智谱(智谱说 Anthropic 兼容协议,借力而非绑定);
将来若接异构格式(OpenAI 原生等),只换本文件内部,调用方零改动。

调用观测层(P4 第五轮追加):包一层 messages.create,每次模型调用打
「⋯ 模型调用 #N…」/「✓ #N 完成 · 耗时 · tokens」两行——备课/调研跑在后台
子进程(python -u),这些行实时进任务日志,页面 JobFeed 就能看到模型全程
在干活(此前两次阶段 print 之间的几分钟是全静默的)。

双 key 故障切换(2026-11-17):主 key 认证/配额失败(401/403/429)时自动切
备用 key(ZHIPU_API_KEY_BACKUP)并重试本次调用,进程内记住切换状态不再回头
撞主 key。只切「key 用不了」类错误——超时/连接/5xx 属网络或中转问题,换
key 无用,不切。create 与 stream 构造期都兜(stream 的 HTTP 请求在构造时
同步发起,认证错当场抛出);流中途的网络断连不属此列。key 日志只打掩码。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from typing import Any

import httpx
from anthropic import Anthropic, APIConnectionError, APIError, APIStatusError
from anthropic._exceptions import AuthenticationError, PermissionDeniedError, RateLimitError

from app.core.call_budget import (
    PREP_REVIEW_RETRY_POLICY,
    active_attempt_deadline,
    current_budget,
    current_harness_context,
)
from app.core.config import settings
from app.core.cost_runtime import check_activity, controlled, provider_attempt, provider_call
from app.core.deadline import DeadlineExceeded, call_before_deadline, remaining_seconds
from app.core.harness_policy import current_manifest
from app.core.trace import digest

# 模块级单例:避免每次调用新建连接;key 切换时置 None 触发重建
_client: Anthropic | None = None
_primary_client: Anthropic | None = None
_using_backup = False  # 已切到备用 key(持续性故障,切了就不回头撞主 key)
_call_no = 0  # 模型调用序号(后台子进程内 = 本任务第几次调用)
_CLIENT_LOCK = threading.RLock()
LOGGER = logging.getLogger(__name__)

_KEY_ERRORS = (AuthenticationError, PermissionDeniedError, RateLimitError)


def _response_diagnostic(response: httpx.Response | None) -> dict[str, Any]:
    if response is None:
        return {}
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    request_id = response.headers.get("request-id") or response.headers.get("x-request-id", "")
    length = response.headers.get("content-length", "")
    try:
        body_bytes: int | None = len(response.content)
    except httpx.ResponseNotRead:
        body_bytes = None
    return {
        "status_code": response.status_code,
        "content_type": content_type if content_type in (
            "application/json", "text/event-stream", "text/html", "text/plain") else "other",
        "response_bytes": body_bytes,
        "declared_bytes": (int(length) if len(length) <= 20 and length.isascii()
                           and length.isdigit() else None),
        "request_id": request_id if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", request_id) else None,
    }


class LLMResponseError(RuntimeError):
    def __init__(self, kind: str, response: httpx.Response | None = None,
                 message: Any = None, *, complete: bool = False,
                 cause_type: str | None = None) -> None:
        super().__init__(f"模型响应无效:{kind}")
        self.kind = kind
        self.diagnostic = _response_diagnostic(response)
        if cause_type:
            self.diagnostic["cause_type"] = cause_type
        self.usage = {
            key: value for key in ("input_tokens", "output_tokens",
                                   "cache_read_input_tokens", "cache_creation_input_tokens")
            if type(value := getattr(getattr(message, "usage", None), key, None)) is int
            and value >= 0
        }
        self.usage_complete = complete


def classify_review_failure(error: BaseException) -> dict[str, Any]:
    """B uses positive transport evidence, never the HTTP status alone."""
    category = "code"
    evidence = "local_exception_type"
    if isinstance(error, APIStatusError):
        body = json.dumps(error.body, ensure_ascii=False, default=str).lower()
        evidence = "http_error_body_report"
        if error.status_code in (400, 401, 403, 404, 413, 422):
            category = "configuration"
        elif "empty-reply" in body or re.search(
                r"(reasoning|output|token).{0,60}(exhaust|budget|limit)", body):
            category = "output_resource"
            evidence = "relay_reported_output_resource_not_verified_usage"
        elif error.status_code in (408, 429, 500, 502, 503, 504, 529) and any(
                word in body for word in ("eof", "connection reset", "connection closed",
                                          "timed out", "timeout", "temporarily unavailable",
                                          "overloaded")):
            category = "transport"
        else:
            category = "service_unclassified"
    elif isinstance(error, httpx.TransportError) or (
            isinstance(error, APIConnectionError)
            and isinstance(error.__cause__, httpx.TransportError)):
        category = "transport"
        evidence = "sdk_transport_exception_cause"
    elif isinstance(error, APIConnectionError):
        category = "code" if error.__cause__ is not None else "service_unclassified"
    elif isinstance(error, LLMResponseError):
        category = ("transport" if error.kind == "stream_transport_error"
                    else "format")
        evidence = "validated_stream_boundary"
    elif isinstance(error, json.JSONDecodeError):
        category = "format"
    return {"category": category, "retryable": category == "transport", "evidence": evidence,
            **(_response_diagnostic(error.response) if isinstance(error, APIStatusError) else {})}


def describe_call_error(error: Exception) -> dict[str, Any] | None:
    if not isinstance(error, (LLMResponseError, json.JSONDecodeError,
                              APIError, httpx.TransportError)):
        return None
    diagnostic = (_response_diagnostic(error.response) if isinstance(error, APIStatusError)
                  else error.diagnostic if isinstance(error, LLMResponseError) else {})
    return {
        "kind": error.kind if isinstance(error, LLMResponseError) else type(error).__name__,
        "retryable": (False if getattr(error, "prep_transport_stopped", False) else
                      isinstance(error, (LLMResponseError, json.JSONDecodeError,
                                        APIConnectionError, httpx.TransportError))
        or (isinstance(error, APIStatusError)
            and (error.status_code in (408, 409, 429) or 500 <= error.status_code < 600))),
        "diagnostic": diagnostic,
        "known_usage": error.usage if isinstance(error, LLMResponseError) else {},
        "usage_complete": error.usage_complete if isinstance(error, LLMResponseError) else False,
        "stack": [{"file": frame.filename.rsplit("/", 1)[-1], "line": frame.lineno,
                   "function": frame.name}
                  for frame in traceback.extract_tb(error.__traceback__)[-8:]],
    }


def _collect_message(messages: Any, kwargs: dict[str, Any], deadline: float | None = None,
                     opened_stream: list[Any] | None = None) -> Any:
    response = None
    snapshot = None
    finished = False
    opened: set[int] = set()
    closed: set[int] = set()
    arguments: dict[int, str] = {}
    try:
        with messages.stream(**kwargs) as stream:
            if opened_stream is not None:
                opened_stream.append(stream)
            if remaining_seconds(deadline) <= 0:
                raise DeadlineExceeded("流式连接建立时工作期限已到")
            response = stream.response
            from app.core.job_progress import ensure_job_active

            ensure_job_active()
            for event in stream:
                check_activity()
                ensure_job_active()
                if remaining_seconds(deadline) <= 0:
                    raise DeadlineExceeded("流式响应已超过工作期限")
                snapshot = stream.current_message_snapshot
                if event.type == "content_block_start":
                    opened.add(event.index)
                elif event.type == "content_block_stop":
                    closed.add(event.index)
                elif event.type == "content_block_delta" and event.delta.type == "input_json_delta":
                    arguments[event.index] = (arguments.get(event.index, "")
                                              + event.delta.partial_json)
                elif event.type == "message_stop":
                    finished = True
            if not finished:
                raise LLMResponseError("incomplete_stream", response, snapshot)
            message = stream.get_final_message()
            if message.stop_reason == "max_tokens":
                return message
            if not message.stop_reason or opened != closed:
                raise LLMResponseError("incomplete_message", response, message, complete=True)
            for index, block in enumerate(message.content):
                if block.type != "tool_use":
                    continue
                if block.name == "write_section":
                    from app.core.trace import update_run

                    update_run(section_tool_protocol_observation={
                        "tool_id": block.id, "name": block.name,
                        "raw_input_json_delta": arguments.get(index), "sdk_input": block.input,
                        "input_schema": next((tool.get("input_schema") for tool in
                            kwargs.get("tools", []) if tool.get("name") == block.name), None),
                        "source": "relay_response_input_json_delta_only",
                        "thinking_saved": False, "upstream_conversion_observed": False})
                decoded = json.loads(arguments[index]) if index in arguments else block.input
                if not isinstance(decoded, dict) or decoded != block.input:
                    raise LLMResponseError("invalid_tool_json", response, message, complete=True)
            if message.stop_reason == "tool_use" and not any(
                block.type == "tool_use" for block in message.content
            ):
                raise LLMResponseError("missing_tool_call", response, message, complete=True)
            return message
    except LLMResponseError:
        raise
    except (httpx.TransportError, APIError) as exc:
        if response is None or (isinstance(exc, APIStatusError) and exc.status_code >= 400):
            raise
        kind = "stream_transport_error" if isinstance(exc, httpx.TransportError) else "stream_error"
        raise LLMResponseError(kind, response, snapshot, cause_type=type(exc).__name__) from None
    except (ValueError, RuntimeError, AssertionError, IndexError, KeyError,
            TypeError, AttributeError):
        if response is None:
            raise
        raise LLMResponseError("invalid_stream_json", response, snapshot,
                               complete=finished) from None


def _mask(key: str) -> str:
    return f"{key[:8]}…{key[-4:]}" if len(key) > 16 else "…"


def _build(*, primary_only: bool = False) -> Anthropic:
    """按当前 key 状态构建底层客户端(切换=清 _client 后由这里重建)。"""
    backup = settings.zhipu_api_key_backup
    harness = current_harness_context()
    backup_disabled = primary_only or bool(harness and harness.model_policy
                           and harness.model_policy.get("application_backup") == "disabled")
    key = backup if _using_backup and backup and not backup_disabled else settings.llm_api_key
    return Anthropic(
        base_url=settings.llm_base_url,
        api_key=key or "not-set",
        timeout=60.0,  # 时间维度终止:单次调用超 60s 判死,补 MAX_TURNS(次数)兜不住的盲区
        max_retries=0 if primary_only else 2,
        # keep-alive 保鲜(同上事故):进程长跑一天后,池里的空闲连接被中转单方面
        # 掐死,客户端拿死连接干等——表现为「新进程全通、服务进程全挂」。缩短
        # 复用寿命到 60s,少碰陈旧连接;掐断重连交给上面的 max_retries
        http_client=httpx.Client(
            timeout=60.0,
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=60),
        ),
    )


def _raw_client() -> Anthropic:
    global _client
    if _client is None:
        _client = _build()
    return _client


def _switch_to_backup(err: Exception) -> bool:
    with _CLIENT_LOCK:
        return _switch_locked(err)


def _switch_locked(err: Exception) -> bool:
    """主 key 认证/配额失败 → 切备用 key 并重建客户端。返回是否切成功。"""
    global _client, _using_backup
    harness = current_harness_context()
    if (harness and harness.model_policy
            and harness.model_policy.get("application_backup") == "disabled"):
        return False
    backup = settings.zhipu_api_key_backup
    if _using_backup or not backup:
        print(
            f"✗ LLM key 不可用({_mask(settings.llm_api_key or '?')},"
            f"{err.__class__.__name__})且未配置备用 key",
            flush=True,
        )
        return False
    _using_backup = True
    _client = None  # 清单例,_raw_client() 重建时用备用 key
    print(
        f"⚠ 主 LLM key 不可用({err.__class__.__name__}),"
        f"已切换备用 key({_mask(backup)})重试本次调用,后续调用直接走备用 key",
        flush=True,
    )
    return True


def _guard(make_call: Callable[[], Any]) -> Any:
    """key 故障切换守卫:认证/配额类异常切备用 key 重试一次;备 key 再失败原样抛。
    make_call 是工厂——重试时重新解析客户端(切换后 _client 已清,重建即用备用 key),
    不能复用切换前捕获的旧 client(那会让重试仍走主 key,实测踩过)。"""
    global _using_backup
    try:
        return make_call()
    except _KEY_ERRORS as e:
        if _using_backup or not settings.zhipu_api_key_backup:
            raise
        if not _switch_to_backup(e):
            raise
        return make_call()


class _StreamWithFallback:
    """Own one entered stream and one admission through consumption and close."""

    def __init__(self, resolve: Callable[[], tuple[Any, dict[str, Any]]],
                 request: dict[str, Any], *, primary_only: bool) -> None:
        self._resolve = resolve
        self._request = request
        self._primary_only = primary_only
        self._mgr: Any = None
        self._entered: Any = None
        self._iterator: Any = None
        self._attempt_context: Any = None
        self._attempt: Any = None
        self._closed = False
        self._deadline: float | None = None
        self._timer: threading.Timer | None = None

    def _check(self) -> None:
        if self._deadline is not None and time.perf_counter() >= self._deadline:
            raise DeadlineExceeded("流式调用已超过单次动作时限")
        check_activity()

    def _interrupt(self) -> None:
        # Closing a transport is best effort; retained unknown/late evidence does
        # not depend on cancellation succeeding.
        try:
            if self._entered is not None:
                self._entered.close()
        except Exception:
            LOGGER.exception("stream deadline close failed")

    def __enter__(self) -> Any:
        if self._attempt_context is not None or self._closed:
            raise RuntimeError("stream already entered or closed")
        if controlled():
            from app.core.harness_resources import COST_CONTROL

            self._deadline = time.perf_counter() + int(COST_CONTROL["single_action_seconds"])
            self._timer = threading.Timer(
                int(COST_CONTROL["single_action_seconds"]), self._interrupt
            )
            self._timer.daemon = True
            self._timer.start()
        for index in range(2):
            attempt_context = None
            admitted = False
            try:
                self._check()
                messages, route = self._resolve()
                attempt_context = provider_attempt(kind="model", request=self._request,
                    route=route, on_stop=self._interrupt)
                attempt = attempt_context.__enter__()
                admitted = True
                attempt.complete = False
                self._mgr = messages.stream(**self._request)
                self._check()
                attempt.before_send()
                self._entered = self._mgr.__enter__()
                self._check()
            except BaseException as error:
                if admitted and attempt_context is not None:
                    attempt_context.__exit__(type(error), error, error.__traceback__)
                if (index == 0 and not self._primary_only and isinstance(error, _KEY_ERRORS)
                        and _switch_to_backup(error)):
                    continue
                if self._timer:
                    self._timer.cancel()
                self._interrupt()
                raise
            self._attempt_context, self._attempt = attempt_context, attempt
            self._iterator = iter(self._entered)
            return self
        raise RuntimeError("stream entry exhausted")

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        from app.core.job_progress import ensure_job_active

        if self._closed:
            raise StopIteration
        self._check()
        ensure_job_active()
        try:
            event = next(self._iterator)
        except BaseException:
            self._check()
            raise
        self._attempt.response = self._entered.current_message_snapshot
        if event.type == "message_stop":
            self._attempt.complete = True
        self._check()
        return event

    @property
    def text_stream(self) -> Any:
        for event in self:
            if event.type == "content_block_delta" and event.delta.type == "text_delta":
                yield event.delta.text

    def until_done(self) -> None:
        for _event in self:
            pass

    def get_final_message(self) -> Any:
        self.until_done()
        self._attempt.response = self._entered.get_final_message()
        return self._attempt.response

    def __exit__(self, *args: Any) -> Any:
        if self._closed:
            return None
        self._closed = True
        if self._timer:
            self._timer.cancel()
        try:
            if self._mgr is not None:
                self._mgr.__exit__(*args)
        except BaseException as error:
            if args and args[0] is not None:
                LOGGER.exception("stream close failed while preserving original control flow")
                return self._attempt_context.__exit__(*args) if self._attempt_context else None
            if self._attempt_context:
                self._attempt_context.__exit__(type(error), error, error.__traceback__)
            raise
        return self._attempt_context.__exit__(*args) if self._attempt_context else None

    def close(self) -> None:
        self.__exit__(None, None, None)

    def __getattr__(self, name: str) -> Any:
        if controlled() and name not in {"response", "current_message_snapshot"}:
            raise AttributeError("unsupported controlled stream operation: " + name)
        target = self._entered if self._entered is not None else self._mgr
        return getattr(target, name)


def _fmt_tokens(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class _ObservedMessages:
    """调用观测与key切换;collect_stream显式启用完整SSE收集和工具JSON校验。"""

    def __init__(self, options: dict[str, Any], primary_only: bool = False) -> None:
        self._options = options
        self._primary_only = primary_only

    def _messages(self) -> Any:
        global _primary_client
        harness = current_harness_context()
        if self._primary_only or bool(harness and harness.model_policy):
            if _primary_client is None:
                _primary_client = _build(primary_only=True)
            return _primary_client.with_options(**{**self._options, "max_retries": 0}).messages
        c = _raw_client()
        if controlled() or current_budget() is not None or current_harness_context() is not None:
            return c.with_options(**{**self._options, "max_retries": 0}).messages
        return c.with_options(**self._options).messages if self._options else c.messages

    def _route(self, request: dict[str, Any], messages: Any) -> dict[str, Any]:
        harness = current_harness_context()
        primary = self._primary_only or bool(harness and harness.model_policy)
        # This is the final with_options client, including backup and overrides.
        # Only an irreversible credential fingerprint is persisted, never a key.
        client = messages._client
        http_client = getattr(client, "_client", None)
        headers = {str(name).lower(): value
                   for name, value in getattr(http_client, "headers", {}).items()}
        headers.update({str(name).lower(): value
                        for name, value in client.default_headers.items()})
        extra_headers = request.get("extra_headers")
        if isinstance(extra_headers, Mapping):
            for name, value in extra_headers.items():
                headers[str(name).lower()] = value
        auth = {name: value for name, value in headers.items()
                if name in {"x-api-key", "authorization"} and isinstance(value, str) and value}
        extra_body = request.get("extra_body")
        model = (extra_body.get("model", request.get("model"))
                 if isinstance(extra_body, Mapping) else request.get("model"))
        route = {"provider": "anthropic-compatible", "base_url": str(client.base_url),
                 "model": model,
                 "key_role": "backup" if _using_backup and not primary else "primary",
                 "routing_ref": digest({"headers": {name: value for name, value in headers.items()
                     if name not in {"x-api-key", "authorization"} and isinstance(value, str)},
                     "client_query": client.default_query,
                     "request_query": request.get("extra_query")})}
        # Dynamic auth/middleware can alter credentials after admission. Without
        # a trustworthy static route, cash stays unknown instead of guessing.
        hooks = getattr(http_client, "event_hooks", {}).get("request", [])
        if (auth and client.custom_auth is None and not client.middleware
                and not hooks and getattr(http_client, "auth", None) is None):
            route["credential_ref"] = "sha256:" + digest(auth)
        return route

    def _resolve(self, request: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        with _CLIENT_LOCK:
            messages = self._messages()
            return messages, self._route(request, messages)

    def create(self, *, collect_stream: bool = False, deadline: float | None = None,
               budget_logical_id: str | None = None,
               **kwargs: Any) -> Any:
        harness = current_harness_context()
        if controlled() and kwargs.get("stream"):
            raise ValueError("use messages.stream for controlled streaming")
        if harness and harness.model_policy:
            requested_model = harness.model_policy.get("model")
            if isinstance(requested_model, str) and requested_model:
                kwargs["model"] = requested_model
        if harness is not None:
            harness.ledger.wait_for_capacity(deadline=deadline)
        elif remaining_seconds(deadline) <= 0:
            raise DeadlineExceeded("工作期限已到,未开始模型调用")
        global _call_no
        _call_no += 1
        n = _call_no
        t0 = time.time()
        print(f"⋯ 模型调用 #{n}…", flush=True)
        budget = current_budget()
        policy_b = bool(budget and budget.review_policy == PREP_REVIEW_RETRY_POLICY)
        if budget_logical_id is not None and not policy_b:
            raise ValueError("显式logical身份只适用于已绑定的B政策")
        local_logical_id = (budget_logical_id or budget.logical()) if budget else ""
        existing = (next((item["id"] for item in harness.ledger.data["logical_calls"]
                         if item.get("metadata", {}).get("prep_logical_id") == local_logical_id),
                        None) if harness and policy_b else None)
        harness_logical_id = existing or (
            harness.ledger.logical(
                stage="llm",
                operation="model",
                metadata={"model": kwargs.get("model", ""),
                          **({"prep_logical_id": local_logical_id,
                              "retry_policy": PREP_REVIEW_RETRY_POLICY} if policy_b else {})},
            )
            if harness else ""
        )

        def make_call() -> Any:
            from app.core.job_progress import ensure_job_active

            ensure_job_active()
            if harness is not None:
                harness.ledger.wait_for_capacity(deadline=deadline)
            elif remaining_seconds(deadline) <= 0:
                raise DeadlineExceeded("工作期限已到,未开始传输补试")
            requested_timeout = kwargs.get("timeout", self._options.get("timeout", 60.0))
            timeout_reserve = (
                max(0.0, float(requested_timeout))
                if isinstance(requested_timeout, (int, float)) else 60.0
            )
            local_attempt_id = budget.attempt(local_logical_id, kwargs) if budget else ""
            try:
                harness_attempt_id = (
                    harness.ledger.attempt(harness_logical_id, kwargs, kind="model",
                        reserved_active_seconds=timeout_reserve, deadline=deadline)
                    if harness else ""
                )
            except BaseException as error:
                if budget:
                    budget.settle_not_dispatched(local_attempt_id,
                        expected_hash=budget.fingerprint,
                        reason="shared_admission_refused_before_sdk",
                        evidence={"error_type": type(error).__name__,
                                  "harness_logical_id": harness_logical_id,
                                  "request_hash": digest(kwargs)})
                raise
            harness_reservation = (harness.ledger.attempt_reservation(harness_attempt_id)
                                   if harness else 0.0)
            attempt_started = time.perf_counter()
            opened_stream: list[Any] = []

            def close_stream() -> None:
                for stream in opened_stream:
                    try:
                        stream.close()
                    except Exception:
                        pass

            active_deadline_context = (
                active_attempt_deadline(harness.ledger, harness_reservation)
                if harness and not controlled() else nullcontext()
            )
            with active_deadline_context:
                effective_deadline = deadline
                if harness is not None and not controlled():
                    effective_deadline = (harness.deadline if deadline is None
                                          else min(deadline, harness.deadline))
                try:
                    messages, route = self._resolve(kwargs)
                    def dispatch() -> Any:
                        return provider_call(lambda: _collect_message(messages, kwargs,
                            effective_deadline, opened_stream) if collect_stream else
                            messages.create(**kwargs), kind="model", request=kwargs,
                            route=route, logical_id=harness_logical_id or local_logical_id or None,
                            on_stop=close_stream)

                    response = call_before_deadline(
                        dispatch, effective_deadline, on_timeout=close_stream
                    )
                except BaseException as error:
                    if budget:
                        budget.finish(local_attempt_id, error=error)
                    if harness:
                        harness.ledger.finish(
                            harness_attempt_id,
                            error=error,
                            active_time_seconds=max(0.0, time.perf_counter() - attempt_started),
                        )
                    raise
                if budget:
                    budget.finish(local_attempt_id, response=response)
                if harness:
                    harness.ledger.finish(
                        harness_attempt_id,
                        response=response,
                        active_time_seconds=max(0.0, time.perf_counter() - attempt_started),
                    )
                return response

        try:
            if policy_b:
                while True:
                    try:
                        resp = make_call()
                        break
                    except Exception as error:
                        assert budget is not None
                        attempts = [item for item in budget.snapshot()["attempts"]
                                    if item["logical_call_id"] == local_logical_id
                                    and item.get("dispatched") is not False]
                        if (classify_review_failure(error)["retryable"] and len(attempts) < 2
                                and attempts and attempts[-1]["status"] != "started"):
                            continue
                        if classify_review_failure(error)["category"] != "format":
                            error.__dict__["prep_transport_stopped"] = True
                        raise
            else:
                resp = make_call() if self._primary_only else _guard(make_call)
        except Exception as exc:
            cause = type(exc.__cause__).__name__ if exc.__cause__ else "unknown"
            print(f"✗ 模型调用 #{n} 失败 · {time.time() - t0:.1f}s · "
                  f"{type(exc).__name__}/{cause} · "
                  f"timeout={kwargs.get('timeout', self._options.get('timeout', 60.0))}",
                  flush=True)
            if failure := describe_call_error(exc):
                print("响应诊断:" + json.dumps(failure, ensure_ascii=False), flush=True)
            raise
        dt = time.time() - t0
        usage = getattr(resp, "usage", None)
        it = int(getattr(usage, "input_tokens", 0) or 0)
        ot = int(getattr(usage, "output_tokens", 0) or 0)
        cached = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        created = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        print(
            f"✓ 模型调用 #{n} 完成 · {dt:.1f}s · in {_fmt_tokens(it)} / out {_fmt_tokens(ot)} tok"
            f" · cache read {_fmt_tokens(cached)} / create {_fmt_tokens(created)}",
            flush=True,
        )
        return resp

    def stream(self, **kwargs: Any) -> Any:
        harness = current_harness_context()
        if harness and harness.model_policy:
            kwargs["model"] = harness.model_policy["model"]
        if controlled():
            from app.core.harness_resources import COST_CONTROL

            bound = float(COST_CONTROL["single_action_seconds"])
            timeout = kwargs.get("timeout", self._options.get("timeout", 60.0))
            if isinstance(timeout, httpx.Timeout):
                kwargs["timeout"] = httpx.Timeout(**{
                    name: min(bound, value) if value is not None else bound
                    for name in ("connect", "read", "write", "pool")
                    for value in [getattr(timeout, name)]
                })
            else:
                kwargs["timeout"] = min(bound, float(timeout)) if timeout is not None else bound
        return _StreamWithFallback(lambda: self._resolve(kwargs), kwargs,
            primary_only=self._primary_only)

    def __getattr__(self, name: str) -> Any:
        if controlled():
            raise AttributeError("unsupported controlled messages operation: " + name)
        return getattr(self._messages(), name)


class _ObservedClient:
    """观测包装:with_options 派生同样带观测与 key 切换;其余透传。"""

    def __init__(self, options: dict[str, Any] | None = None,
                 primary_only: bool = False) -> None:
        self._options = options or {}
        self._primary_only = primary_only

    @property
    def messages(self) -> _ObservedMessages:
        return _ObservedMessages(self._options, self._primary_only)

    def with_options(self, **kwargs: Any) -> _ObservedClient:
        return _ObservedClient({**self._options, **kwargs}, self._primary_only)

    def __getattr__(self, name: str) -> Any:
        if controlled():
            raise AttributeError("unsupported controlled client operation: " + name)
        c = _raw_client()
        return getattr(c.with_options(**self._options) if self._options else c, name)


def get_llm_client(*, primary_only: bool = False) -> Any:
    """返回项目统一的 LLM 客户端(带调用观测层+双 key 故障切换)。
    base_url/key 由 settings 决定,换模型改配置即可。"""
    return _ObservedClient(primary_only=primary_only)


def effective_model(default: str | None = None) -> str:
    """Return the task-bound model when a Harness execution policy is active."""
    harness = current_harness_context()
    if harness and harness.model_policy:
        model = harness.model_policy.get("model")
        if isinstance(model, str) and model:
            return model
    manifest = current_manifest()
    policy = manifest.get("model_policy") if manifest else None
    if isinstance(policy, dict) and isinstance(policy.get("model"), str):
        return str(policy["model"])
    return default or settings.llm_model
