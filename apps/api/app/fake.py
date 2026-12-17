import asyncio
import json
import re
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from app.backend import T, TextDelta, ToolCall
from app.depth import DEFAULT_DEPTH, RULES, effective_depth
from app.schemas import FetchedPage, SearchHit

QUOTE = "先在小范围验证结果，再逐步扩大使用范围，能让问题更早暴露。"
FAKE_TEXT = (
    "这是演示资料，用于离线走通课堂流程，不是真实生产案例。"
    + QUOTE
    + "学习时先理解概念的前提，再编写最小示例，记录输入与输出。" * 20
)


@dataclass
class Step:
    value: Any = None
    pause: bool = False
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)

    async def run(self) -> Any:
        self.entered.set()
        try:
            if self.pause:
                await self.release.wait()
            if isinstance(self.value, Exception):
                raise self.value
            return self.value
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class FakeBackend:
    def __init__(self) -> None:
        self.steps: dict[str, deque[Step]] = defaultdict(deque)
        self.calls: list[dict[str, Any]] = []

    def plan(self, kind: str, value: Any = None, *, pause: bool = False) -> Step:
        step = Step(value, pause)
        self.steps[kind].append(step)
        return step

    def ensure_configured(self) -> None:
        pass

    async def resolve(self, kind: str, default: Callable[[], Any], **kwargs: Any) -> Any:
        self.calls.append({"kind": kind, **kwargs})
        if not self.steps[kind]:
            return default()
        value = await self.steps[kind].popleft().run()
        return default() if value is None else value

    async def complete_json(
        self,
        *,
        kind: str,
        system: str,
        user: str,
        schema: type[T],
        validate: Callable[[T], None] | None = None,
    ) -> T:
        value = await self.resolve(kind, lambda: self.sample(kind, user), system=system, user=user)
        result = value if isinstance(value, schema) else schema.model_validate(value)
        if validate:
            validate(result)
        return result

    async def complete_text(
        self,
        *,
        kind: str,
        system: str,
        user: str,
        validate: Callable[[str], None] | None = None,
    ) -> str:
        text = cast(
            str, await self.resolve(kind, lambda: self.sample_text(kind), system=system, user=user)
        )
        if validate:
            validate(text)
        return text

    @staticmethod
    def sample_text(kind: str) -> str:
        if kind != "slides":
            return "演示回答"
        pages = [
            "# 从理解到实践",
            "## 本节目标\n\n用最小示例验证理解",
            "## 建立概念\n\n明确输入、输出和适用条件",
            "## 拆解步骤\n\n<v-clicks>\n- 准备输入\n- 运行示例\n- 对照结果\n</v-clicks>",
            "## 动手实践\n\n```python\nprint('Hello, classroom')\n```",
            "<!-- 坑与经验 -->",
            "## 小结\n\n解释原理，完成验证，再逐步扩大范围。",
        ]
        return "\n\n---\n\n".join(
            page + ("\n\n<!-- 先观察，再解释为什么。 -->" if not page.startswith("<!--") else "")
            for page in pages
        )

    def sample(self, kind: str, user: str) -> Any:
        if kind == "intent":
            data = json.loads(user)
            draft = data["draft"]
            text = data["text"]
            if not draft["topic"]["value"]:
                draft["topic"] = {"value": text[:24], "origin": "user", "quote": text}
            draft["goal"] = {"value": "理解原理并做出可运行的小项目", "origin": "assistant"}
            if not draft["depth"]["value"]:
                draft["depth"] = {"value": "能上手", "origin": "assistant"}
            for depth in sorted(RULES, key=len, reverse=True):
                if depth in text:
                    draft["depth"] = {"value": depth, "origin": "user", "quote": text}
                    break
            if len(data["history"]) > 1:
                draft["basis"] = {"value": text, "origin": "user", "quote": text}
            return {
                "reply": "建议先打好概念基础，再做一个最小项目。你现在有哪些相关基础？"
                if len(data["history"]) < 2
                else "定位已经清楚：先理解，再动手。可以确认并生成路线了。",
                "asked": len(data["history"]) < 2,
                "ready": len(data["history"]) >= 2,
                "draft": draft,
            }
        if kind in ("route", "revise"):
            data = json.loads(user)
            nodes = data.get("nodes") or [
                {
                    "title": title,
                    "goal": goal,
                    "kind": node_kind,
                    "why": "为后续实践建立可靠基础",
                    "keywords": [title, "官方文档"],
                    "basis": ["principle:depth_nodes", "principle:concept_first"],
                }
                for title, goal, node_kind in [
                    ("建立全局认识", "说清核心概念和适用边界", "概念"),
                    ("搭建最小示例", "运行一个最小示例并解释输出", "实操"),
                    ("理解核心机制", "用自己的话解释核心流程", "概念"),
                    ("完成小型项目", "独立串联步骤并验证结果", "实操"),
                    ("验证与复盘", "发现边界问题并写出改进方案", "实操"),
                ]
            ]
            depth = data.get("depth") or effective_depth(data.get("draft", {}))
            while kind == "route" and len(nodes) < RULES[depth].route_nodes[0]:
                nodes.append(
                    {
                        "title": f"进阶验证{len(nodes) + 1}",
                        "goal": "验证适用边界",
                        "kind": "实操",
                        "why": "按深度规则安排",
                        "keywords": [],
                        "basis": ["principle:depth_nodes"],
                    }
                )
            if kind == "route":
                for value in data.get("draft", {}).get("scope_in", {}).get("value", []):
                    nodes[0]["keywords"].append(value)
            if kind == "revise":
                nodes = [
                    {
                        field: node[field]
                        for field in ("key", "title", "goal", "kind", "why", "keywords", "basis")
                        if field in node
                    }
                    for node in nodes
                ]
                nodes[-1]["why"] = "根据调整要求加强复盘：" + data["text"][:40]
            return {"nodes": nodes, "assumptions": ["按每节约40分钟安排", "演示资料仅用于验证流程"]}
        if kind == "evidence_review":
            return {
                "items": [
                    {"id": item["id"], "verdict": "supported", "reason": "离线演示复核通过"}
                    for item in json.loads(user)["items"]
                ]
            }
        if kind == "knowledge_supplement":
            data = json.loads(user)
            deficits = data["deficits"]
            evidence = [{"source_ids": ["S1"], "quote": QUOTE}]
            retained = data["retained_knowledge"]
            return {
                "concepts": [
                    {
                        "title": f"补充概念{len(retained['concepts']) + i + 1}",
                        "body": "先在小范围验证结果，再逐步扩大使用范围。",
                        "prerequisites": "先在小范围验证",
                        "boundaries": "逐步扩大范围",
                        "tradeoffs": "能让问题更早暴露",
                        "internals": "先验证，再扩大使用范围",
                        "evidence": evidence,
                    }
                    for i in range(deficits["concepts"])
                ],
                "practices": [
                    {
                        "title": f"补充实践{len(retained['practices']) + i + 1}",
                        "body": "先在小范围验证结果。",
                        "code": 'print("小范围验证")' if i < deficits["codes"] else "",
                        "verify": "验证结果，记录暴露的问题",
                        "prerequisites": "先准备最小输入",
                        "boundaries": "先在小范围验证",
                        "tradeoffs": "问题能更早暴露",
                        "internals": "先验证，再扩大范围",
                        "evidence": evidence,
                    }
                    for i in range(
                        deficits["practices"] + data.get("replace_practices_without_code", 0)
                    )
                ],
                "pitfalls": [
                    {
                        "title": f"补充坑点{len(retained['pitfalls']) + i + 1}",
                        "symptom": "问题较晚暴露",
                        "cause": "未先验证结果",
                        "fix": "先在小范围验证",
                        "evidence": evidence,
                    }
                    for i in range(deficits["insights"])
                ],
                "experiences": [],
            }
        match = re.search(r"^深度: (.+)$", user, re.M)
        depth = match.group(1) if match else DEFAULT_DEPTH
        rule = RULES[depth]
        evidence = [{"source_ids": ["S1"], "quote": QUOTE}]
        return {
            "concepts": [
                {
                    "title": f"先理解边界{i + 1}",
                    "body": "先在小范围验证结果，再逐步扩大使用范围。",
                    "prerequisites": "先在小范围验证",
                    "boundaries": "逐步扩大范围",
                    "tradeoffs": "能让问题更早暴露",
                    "internals": "先验证，再扩大使用范围",
                    "evidence": evidence,
                }
                for i in range(rule.concepts[0])
            ],
            "practices": [
                {
                    "title": f"做最小验证{i + 1}",
                    "body": "先在小范围验证结果。",
                    "code": 'print("小范围验证")',
                    "verify": "验证结果，记录暴露的问题",
                    "evidence": evidence,
                }
                for i in range(rule.practices[0])
            ],
            "pitfalls": [
                {
                    "title": "跳过小范围验证",
                    "symptom": "问题较晚暴露",
                    "cause": "未先验证结果",
                    "fix": "先在小范围验证",
                    "talk": "演示讲稿不进入学习材料",
                    "evidence": evidence,
                }
            ],
            "experiences": [
                {
                    "title": f"逐步扩大范围{i + 1}",
                    "advice": "先验证，再逐步扩大使用范围",
                    "applies_when": "使用范围扩大时",
                    "talk": "演示讲稿",
                    "evidence": evidence,
                }
                for i in range(max(1, rule.insights[0] - 1))
            ],
        }

    async def stream_text(
        self,
        *,
        kind: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8192,
    ) -> AsyncIterator[TextDelta | ToolCall]:
        def default() -> list[TextDelta | ToolCall]:
            if tools is not None:
                if not any(message.get("role") == "tool" for message in messages):
                    return [
                        TextDelta("隐藏的准备文字"),
                        ToolCall("fake-search", "web_search", '{"query":"官方文档 学习实践"}'),
                    ]
                return [TextDelta("NO_SEARCH")]
            if any(
                "无正文依据" in str(message.get("content", ""))
                for message in messages
                if message.get("role") == "user"
            ):
                return [
                    TextDelta("这次没有在课件或搜索结果里找到可引用的依据，我先不回答，避免误导。")
                ]
            content = "\n".join(str(message.get("content", "")) for message in messages)
            citation = "[K1]" if "[K1]" in content else "[1]"
            return [TextDelta(char) for char in "先在小范围验证结果，再逐步扩大范围。" + citation]

        events = await self.resolve(
            kind, default, system=system, messages=messages, tools=tools, max_tokens=max_tokens
        )
        for event in events:
            if isinstance(event, Step):
                event = await event.run()
            if isinstance(event, Exception):
                raise event
            if isinstance(event, (TextDelta, ToolCall)):
                yield event
                await asyncio.sleep(0)

    async def search(self, query: str, *, count: int = 5) -> list[SearchHit]:
        return cast(
            list[SearchHit],
            await self.resolve(
                "search",
                lambda: [
                    SearchHit(
                        title=f"演示资料 {i} · 学习与验证",
                        url=f"https://docs.python.org/3/learning/{i}",
                        snippet="离线演示样例，不是真实联网结果。",
                        published_at=None,
                    )
                    for i in range(1, min(count, 4) + 1)
                ],
                query=query,
                count=count,
            ),
        )

    async def fetch_page(self, url: str, *, follow_redirects: bool = True) -> FetchedPage:
        return cast(
            FetchedPage,
            await self.resolve(
                "fetch",
                lambda: FetchedPage(status="ok", text=FAKE_TEXT),
                url=url,
                follow_redirects=follow_redirects,
            ),
        )

    async def close(self) -> None:
        pass
