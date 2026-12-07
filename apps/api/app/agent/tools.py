"""答疑 Agent 的两个工具:web_search(联网查) 与 read_notes(读知识库)。
另有 fetch_page(抓网页正文)——找资料 Agent 专用实现(答疑清单不含它,铁律8)。

工具返回纯文本(观测走调用侧的轨迹),异常向上抛由循环做错误回收。
"""

from __future__ import annotations

import html as html_mod
import json
import re
import string
import time
import urllib.error
import urllib.request
from base64 import b64encode
from collections.abc import Callable
from http.client import HTTPMessage
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from app.core.call_budget import observed_tool, run_tool_action, run_tool_attempt
from app.core.config import settings
from app.core.cost_runtime import suspend_activity
from app.core.deadline import DeadlineExceeded
from app.core.harness_sources import fixed_fetch, fixed_search
from app.core.trace import digest
from app.services.evidence import normalized_body, snapshot_window


def _net_retry(fn: Any, *args: Any, attempts: int = 3, **kwargs: Any) -> Any:
    """网络类失败的幂等重试(E2E 缺陷#2:SSL 握手超时/连接被掐直接回给模型,
    模型重试又烧 agent 轮次——34 次调用 10 次失败,16 轮烧光未交付)。
    指数退避 2/4/8s;HTTP 4xx(参数/配额类)不重试,直接抛给调用方。"""
    last: Exception | None = None
    for i in range(attempts):
        try:
            # Each transport below owns admission, including retries and fallback.
            return fn(*args, **kwargs)
        except DeadlineExceeded:
            raise
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last = exc
            if i < attempts - 1:
                with suspend_activity():
                    time.sleep(2.0 * (2**i))
    raise last  # type: ignore[misc]


def _http_attempt[Result](
    request: urllib.request.Request,
    function: Callable[[], Result],
    *,
    provider: str,
    action: str,
    timeout: float,
    proxy_ref: str,
    pricing_options: dict[str, Any] | None = None,
) -> Result:
    """Bind the actual request without putting retry metadata or secrets in its route."""
    headers = {name.lower(): value for name, value in request.header_items()}
    auth = {name: value for name, value in headers.items()
            if name in {"authorization", "x-api-key"} and value}
    parsed = urlsplit(request.full_url)
    route = {
        "provider": provider,
        "endpoint": urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1],
                                parsed.path, "", "")),
        "action": action,
        "credential_ref": "sha256:" + digest(auth),
        # Only explicit service options belong to a reusable price route. Query
        # text, body length and transport headers bind the individual request.
        "routing_ref": digest({"method": request.get_method(), "proxy_ref": proxy_ref,
                               "pricing_options": pricing_options or {}}),
    }
    return run_tool_attempt(
        function,
        route=route,
        request={"provider": provider, "action": action, "timeout_seconds": timeout,
                 "request_fingerprint": digest({"url": request.full_url,
                     "method": request.get_method(), "body": request.data, "headers": headers})},
        reserved_active_seconds=timeout,
    )


class _NoHTTPRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: Any, msg: Any, headers: Any, newurl: Any,
    ) -> None:
        return None


def _http_read[Result](
    request: urllib.request.Request, read: Callable[[Any], Result], *,
    provider: str, action: str, timeout: float,
    pricing_options: dict[str, Any] | None = None,
) -> Result:
    """Each send, redirect and explicit retry has its own admission and settlement."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoHTTPRedirect())
    default_headers = opener.addheaders
    opener.addheaders = []
    redirect = urllib.request.HTTPRedirectHandler()
    for hop in range(11):
        parsed = urlsplit(request.full_url)
        if parsed.scheme not in {"http", "https"} or parsed.username is not None:
            raise urllib.error.URLError("工具只支持无内嵌认证的 HTTP/HTTPS 地址")
        body = request.data
        if body is not None and not isinstance(body, bytes):
            raise TypeError("工具请求正文必须是已冻结的字节")
        # Never reuse a Request mutated by a previous proxy/send or global opener.
        prepared = urllib.request.Request(request.full_url, data=body,
            headers=dict(request.header_items()), method=request.get_method())
        prepared.remove_header("Proxy-authorization")
        prepared.add_header("Connection", "close")
        for name, value in [*default_headers, ("Host", parsed.netloc),
                            ("Accept-Encoding", "identity")]:
            if not prepared.has_header(name.capitalize()):
                prepared.add_header(name, value)
        if body is not None:
            if not prepared.has_header("Content-length"):
                prepared.add_header("Content-length", str(len(body)))
            if not prepared.has_header("Content-type"):
                prepared.add_header("Content-type", "application/x-www-form-urlencoded")
        proxies = urllib.request.getproxies()
        bypass = urllib.request.proxy_bypass(parsed.netloc)
        proxy = None if bypass else proxies.get(parsed.scheme)
        if proxy:
            proxy_url = urlsplit(proxy if "://" in proxy else "//" + proxy)
            proxy_scheme = proxy_url.scheme or parsed.scheme
            if proxy_scheme not in {"http", "https"} or (
                parsed.scheme == "http" and proxy_scheme != "http"
            ):
                raise urllib.error.URLError("工具代理不支持此跨协议路由")
            if proxy_url.username and proxy_url.password:
                credentials = unquote(proxy_url.username) + ":" + unquote(proxy_url.password)
                prepared.add_header("Proxy-authorization",
                    "Basic " + b64encode(credentials.encode()).decode("ascii"))
            prepared.set_proxy(unquote(proxy_url.netloc.rsplit("@", 1)[-1]), proxy_scheme)
        proxy_ref = digest({"selected": proxy})

        def send(prepared_request: urllib.request.Request = prepared) -> Result:
            with opener.open(prepared_request, timeout=timeout) as response:
                return read(response)

        try:
            return _http_attempt(prepared, send, provider=provider, action=action,
                                 timeout=timeout, proxy_ref=proxy_ref,
                                 pricing_options=pricing_options)
        except urllib.error.HTTPError as error:
            try:
                location = error.headers.get("Location") or error.headers.get("URI")
                if error.code not in {301, 302, 303, 307, 308} or not location or hop == 10:
                    raise
                target = urljoin(request.full_url, quote(location, encoding="iso-8859-1",
                                                        safe=string.punctuation))
                destination = urlsplit(target)
                if destination.scheme not in {"http", "https"}:
                    raise
                redirect_headers = HTTPMessage()
                for name, value in error.headers.items():
                    redirect_headers[name] = value
                following = redirect.redirect_request(request, error, error.code,
                    error.reason, redirect_headers, target)
                if following is None:
                    raise
                origin = (parsed.scheme, parsed.hostname,
                          parsed.port or (443 if parsed.scheme == "https" else 80))
                next_origin = (destination.scheme, destination.hostname,
                               destination.port or (443 if destination.scheme == "https" else 80))
                if origin != next_origin:
                    for name in ("Authorization", "X-api-key", "Cookie", "Host"):
                        following.remove_header(name)
                following.remove_header("Proxy-authorization")
                request = following
            finally:
                error.close()
    raise AssertionError("bounded redirect loop exhausted")


def _http_json(
    request: urllib.request.Request, *, provider: str, action: str, timeout: float,
    pricing_options: dict[str, Any] | None = None,
) -> Any:
    return _http_read(request, lambda response: json.loads(response.read()),
                      provider=provider, action=action, timeout=timeout,
                      pricing_options=pricing_options)


def _bocha_search(query: str, recency: str | None = None) -> str:
    """博查搜索(中文生态强)。recency: day/week/month/year。"""
    body: dict[str, Any] = {"query": query, "count": 5, "summary": True}
    if recency:
        body["freshness"] = {"day": "oneDay", "week": "oneWeek",
                             "month": "oneMonth", "year": "oneYear"}[recency]
    req = urllib.request.Request(
        "https://api.bochaai.com/v1/web-search",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {settings.search_api_key}",
            "Content-Type": "application/json",
        },
    )
    data = _http_json(req, provider="bocha", action="search", timeout=15,
                      pricing_options={key: value for key, value in body.items() if key != "query"})
    lines = []
    for i, page in enumerate((data.get("data") or {}).get("webPages", {}).get("value", []), 1):
        lines.append(f"[{i}] {page.get('name')}\n{page.get('url')}\n{page.get('summary','')[:300]}")
    return "\n\n".join(lines) or "(无搜索结果)"


def _tavily_search(query: str, recency: str | None = None) -> str:
    """Tavily(LLM 原生,免费 1000/月;官方英文内容强)。"""
    body: dict[str, Any] = {"query": query, "max_results": 5, "search_depth": "basic"}
    if recency:
        body["days"] = {"day": 1, "week": 7, "month": 30, "year": 365}[recency]
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {settings.tavily_api_key}",
            "Content-Type": "application/json",
        },
    )
    data = _http_json(req, provider="tavily", action="search", timeout=15,
                      pricing_options={key: value for key, value in body.items() if key != "query"})
    lines = []
    for i, r in enumerate(data.get("results", []), 1):
        lines.append(f"[{i}] {r.get('title')}\n{r.get('url')}\n{str(r.get('content',''))[:300]}")
    return "\n\n".join(lines) or "(无搜索结果)"


# 引擎注册表:名字 / 调用 / key 探测(顺序即优先级)
def _anysearch_search(query: str, recency: str | None = None) -> str:
    """AnySearch(agent 原生搜索;API 无时间过滤参数,recency 忽略——多引擎合并时由其它引擎兜时效)。"""
    headers = {
        "Content-Type": "application/json",
        "X-Anysearch-Client": "classroom/1.0",
    }
    if settings.anysearch_api_key:
        headers["Authorization"] = f"Bearer {settings.anysearch_api_key}"
    req = urllib.request.Request(
        "https://api.anysearch.com/v1/search",
        data=json.dumps({"query": query, "max_results": 5}).encode(),
        headers=headers,
    )
    envelope = _http_json(req, provider="anysearch", action="search", timeout=20,
                          pricing_options={"max_results": 5, "client": "classroom/1.0"})
    if envelope.get("code", 0) != 0:
        msg = f"(AnySearch 错误:{envelope.get('message', '?')})"
        raise OSError(msg)
    lines = []
    for i, r in enumerate((envelope.get("data") or {}).get("results") or [], 1):
        lines.append(
            f"[{i}] {r.get('title') or '(无题)'}\n{r.get('url')}"
            f"\n{str(r.get('content') or r.get('snippet') or '')[:300]}"
        )
    return "\n\n".join(lines) or "(无搜索结果)"


def anysearch_extract(url: str, *, capture: dict[str, Any] | None = None) -> str:
    """Keep all returned Markdown; an extractor response is not proof of completeness."""
    headers = {
        "Content-Type": "application/json",
        "X-Anysearch-Client": "classroom/1.0",
    }
    if settings.anysearch_api_key:
        headers["Authorization"] = f"Bearer {settings.anysearch_api_key}"
    req = urllib.request.Request(
        "https://api.anysearch.com/v1/extract",
        data=json.dumps({"url": url}).encode(),
        headers=headers,
    )
    envelope = _http_json(req, provider="anysearch", action="extract", timeout=30,
                          pricing_options={"client": "classroom/1.0"})
    if envelope.get("code", 0) != 0:
        msg = f"AnySearch extract 错误:{envelope.get('message', '?')}"
        raise OSError(msg)
    d = envelope.get("data") or {}
    title = str(d.get("title") or url)[:120]
    if capture is not None:
        truncated = d.get("truncated") is True
        capture.update(provider="anysearch", status="truncated" if truncated else "unknown",
                       reason="provider_reported_truncation" if truncated else
                       "provider_completeness_not_verified")
    return f"[{title} | {url}]\n{str(d.get('content') or '')}"




_ENGINES: list[tuple[str, Any, Any]] = [
    ("bocha", _bocha_search, lambda: settings.search_api_key),
    ("anysearch", _anysearch_search, lambda: True),  # 匿名可用,永远参与合并
    ("tavily", _tavily_search, lambda: settings.tavily_api_key),
]

# 引擎熔断(第一批⑤):认证/额度类 403 短期内不会恢复,每次探测浪费一次请求;
# 进程内 TTL 状态(后台 job 是独立子进程,作用域=单任务)。策略类 403(临时风控)
# 与配额 403 不区分——TTL 到期自然重探,误熔断代价低。
_ENGINE_BAN: dict[str, float] = {}
_ENGINE_BAN_TTL = 600.0  # 10 分钟

# query 缓存(第一批⑤):同 query 短 TTL 内直接复用成功结果,省重复请求与等待。
_QUERY_CACHE: dict[str, tuple[float, str]] = {}
_QUERY_CACHE_TTL = 900.0  # 15 分钟


def _engine_available(name: str) -> bool:
    until = _ENGINE_BAN.get(name)
    return until is None or time.time() >= until


def _ban_engine(name: str) -> None:
    _ENGINE_BAN[name] = time.time() + _ENGINE_BAN_TTL
    print(f"⛔ 搜索引擎 {name} 熔断 {_ENGINE_BAN_TTL / 60:.0f} 分钟(认证/额度类失败)", flush=True)


def search_provider() -> str | None:
    """主 provider(单引擎调用,答疑用):博查 → AnySearch → Tavily(跳过熔断中引擎)。"""
    for name, _fn, has_key in _ENGINES:
        if has_key() and _engine_available(name):
            return name
    return None


def _web_search(query: str, recency: str | None = None) -> str:
    """联网搜索:按优先级逐引擎尝试,某引擎失败(余额耗尽/网络/配额)自动换下一个;
    认证/额度类 403 触发 TTL 熔断(期间跳过该引擎);query 结果短 TTL 缓存。
    E2E 缺陷#5:博查 403 余额耗尽时探针/单引擎直接死,而 AnySearch(匿名)/
    Tavily 明明可用——配了多引擎就该用尽。"""
    cache_key = f"{query}|{recency or ''}"
    cached = _QUERY_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < _QUERY_CACHE_TTL:
        return cached[1]
    last_error = ""
    for name, fn, has_key in _ENGINES:
        if not has_key() or not _engine_available(name):
            continue
        try:
            result = str(_net_retry(fn, query, recency))
            _QUERY_CACHE[cache_key] = (time.time(), result)
            return result
        except urllib.error.HTTPError as e:
            last_error = f"{name} HTTP {e.code}"
            if e.code in (401, 403):
                _ban_engine(name)  # 认证/额度类:熔断,期间跳过
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last_error = f"{name} {type(e).__name__}"
    return (f"(搜索失败:{last_error}——基于已有知识回答并注明未经联网核实)"
            if last_error else
            "(搜索不可用:未配置任何搜索 key。请基于已有知识回答,并注明未经联网核实)")


def web_search(query: str, recency: str | None = None) -> str:
    with observed_tool("web_search", stage="research", request={"recency": recency}):
        fixed = fixed_search()
        return fixed if fixed is not None else _web_search(query, recency)


def _web_search_multi(query: str, recency: str | None = None) -> str:
    """多引擎合并观测(找资料 agent 用):博查中文生态 + AnySearch/Tavily 官方英文互补;
    单引擎失败不拖垮整体——把「社区视角」和「官方最新视角」都摆给模型。
    网络类失败每引擎自动重试 3 次(_net_retry);认证/额度 403 触发 TTL 熔断;
    provider 级计时埋点(第一批⑥):分项耗时供并发化决策。
    P2 修正:multi 路径接入与 web_search 同构的 query 缓存(此前缓存只在单引擎
    路径,调研主路径实际调 multi,同 query 仍重复请求)。"""
    cache_key = f"multi|{query}|{recency or ''}"
    cached = _QUERY_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < _QUERY_CACHE_TTL:
        return cached[1]
    parts: list[str] = []
    timings: list[str] = []
    for name, fn, has_key in _ENGINES:
        if not has_key() or not _engine_available(name):
            continue
        t0 = time.time()
        try:
            r = _net_retry(fn, query, recency)
            timings.append(f"{name} {time.time() - t0:.1f}s")
        except urllib.error.HTTPError as e:
            timings.append(f"{name} {time.time() - t0:.1f}s(HTTP{e.code})")
            if e.code in (401, 403):
                _ban_engine(name)
            r = f"(该引擎失败 HTTP {e.code},忽略)"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            timings.append(f"{name} {time.time() - t0:.1f}s({type(e).__name__})")
            r = f"(该引擎网络失败 {type(e).__name__},已重试仍失败,忽略)"
        parts.append(f"## 搜索引擎 {name}\n{r}")
    if timings:
        print(f"  ⏱ 搜索分项: {' | '.join(timings)}", flush=True)
    result = "\n\n".join(parts) if parts else _web_search(query, recency)
    _QUERY_CACHE[cache_key] = (time.time(), result)
    return result


def web_search_multi(query: str, recency: str | None = None) -> str:
    with observed_tool("web_search_multi", stage="research", request={"recency": recency}):
        fixed = fixed_search()
        return fixed if fixed is not None else _web_search_multi(query, recency)


def _read_notes(keyword: str) -> str:
    """按关键词在知识库里找笔记(只读),返回匹配文件名+片段。"""
    kb: Path = settings.kb_dir
    if not kb.is_dir():
        return "(知识库目录不存在)"
    hits: list[str] = []
    for md in kb.rglob("*.md"):
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        if keyword in text or keyword in md.name:
            for m in re.finditer(re.escape(keyword), text):
                start = max(0, m.start() - 80)
                snippet = text[start : m.start() + 120].replace("\n", " ")
                hits.append(f"《{md.relative_to(kb)}》…{snippet}…")
                break  # 每篇取一处
        if len(hits) >= 8:
            break
    return "\n\n".join(hits) or f"(知识库中没有找到「{keyword}」相关笔记)"


def read_notes(keyword: str) -> str:
    return run_tool_action(
        "read_notes", lambda: _read_notes(keyword), stage="tutor"
    )


# ---------------------------------------------------------------------------
# 本地快照回读(T2.6,找资料 agent 专用)
# 调研历史压缩后(T2.5),已抓网页正文退出对话历史,但全文持久化在抓取检查点
# 文件里(research._save_fetch_checkpoint)。read_snapshot 从检查点按 offset 读
# 指定段落——不重新联网;单次输出受限,新快照保存实际取得的完整提取正文。
# 工具函数本身无状态;检查点路径是模块级「当前调研上下文」,由 research._loop
# 开工时注入。后台 job 是独立子进程,同一进程内循环串行执行,单值不互踩;
# 答疑/备课循环不注入,read_snapshot 对它们不可用。
_snapshot_checkpoint: Path | None = None


def set_snapshot_checkpoint(path: Path | str | None) -> None:
    """注入/清除当前调研的抓取检查点路径(research._loop 每次开工时调用)。"""
    global _snapshot_checkpoint
    _snapshot_checkpoint = Path(path) if path else None


def _read_snapshot(
    url: str, offset: int = 0, length: int = 4000, query: str | None = None,
) -> str:
    """从当前调研的抓取检查点回读已保存正文[offset, offset+length)段落。

    纯本地文件读,任何路径都不触网;返回带 offset 标头(含总长与指纹前缀),
    模型逐字引用标头之后的正文段落,仍走既有引文校验链(locate_material 归一
    空白后逐字定位)。
    """
    if _snapshot_checkpoint is None:
        return "(快照不可用:当前循环未注入抓取检查点——本地回读仅限原料调研循环)"
    try:
        cp: Any = json.loads(_snapshot_checkpoint.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"(快照读取失败:检查点文件缺失或损坏({_snapshot_checkpoint.name}))"
    pages = cp.get("pages") if isinstance(cp, dict) else None
    page = pages.get(url) if isinstance(pages, dict) else None
    if not isinstance(page, dict) or not str(page.get("body", "")):
        saved = " ".join(sorted(pages)) if isinstance(pages, dict) else ""
        return f"(快照中没有该 URL:{url[:120]}。已保存的来源:{saved[:400]})"
    body = normalized_body(str(page["body"]))
    try:
        offset, end, matches = snapshot_window(body, offset, length, query)
    except (TypeError, ValueError) as error:
        return f"(参数无效:{error})"
    if query is not None and not matches:
        return f"(已搜索快照剩余正文,未找到{query!r};请换关键词或来源,重复读取不会补出原文)"
    if offset >= end:
        return f"(已到快照末尾,总长{len(body)}字符;不是整篇原文完整的证明,请定位或换来源)"
    chunk = body[offset:end]
    sha = str(page.get("sha256", ""))
    header = (f"[快照 {url} | 字符 {offset}–{end} / 共 {len(body)} "
              f"| sha256:{sha[:16]}]")
    status = page.get("capture", {}).get("status", "unknown")
    tail = (f"\n(采集状态:{status};下一页offset={end})" if end < len(body) else
            f"\n(采集状态:{status};已到快照末尾,缺证时请定位关键词或换来源)")
    return f"{header}\n{chunk}{tail}"


def read_snapshot(
    url: str, offset: int = 0, length: int = 4000, query: str | None = None,
) -> str:
    return run_tool_action(
        "read_snapshot",
        lambda: _read_snapshot(url, offset, length, query),
        stage="research",
    )


def _fetch_page(
    url: str, *, full: bool = False, capture: dict[str, Any] | None = None,
) -> str:
    """取文与输出分开:原料调研保存完整提取正文,其它调用方仍受输出上限约束。

    返回体强制带 [标题|URL] 头——调用方(找资料 agent)引用内容时一定拿得到出处。
    网络类失败自动重试 3 次(_net_retry),不烧 agent 轮次。
    """
    try:
        extracted = (anysearch_extract(url, capture=capture) if capture is not None
                     else anysearch_extract(url))
        return extracted if full else extracted[:8000]
    except DeadlineExceeded:
        raise
    except Exception:  # noqa: BLE001 提取服务不可用/不支持该页 → 本地剥标签兜底
        pass
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; ClassroomResearch/1.0)"}
    )
    def download(*, timeout: float) -> tuple[bytes, str]:
        # Body errors still belong to this transport attempt, before settlement.
        return _http_read(req,
            lambda response: (response.read(2_000_001), response.headers.get("content-type", "")),
            provider="direct", action="fetch", timeout=timeout)

    raw, ctype = _net_retry(download, timeout=20)
    truncated = len(raw) > 2_000_000
    raw = raw[:2_000_000]
    if capture is not None:
        capture.update(provider="direct", status="truncated" if truncated else "complete",
                       reason="download_byte_limit" if truncated else "response_body_received")

    charset = re.search(r"charset=([\w-]+)", ctype)
    text_html = raw.decode(charset.group(1) if charset else "utf-8", errors="replace")

    title_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", text_html)
    title = url
    if title_match:
        title = html_mod.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip()[:120]

    # 去脚本/样式/导航类块 → 去标签 → 还原实体 → 压空白
    body = text_html
    if "text/plain" not in ctype:
        body = re.sub(r"(?is)<(script|style|nav|header|footer|svg)[^>]*>.*?</\1>", " ", body)
        body = re.sub(r"(?s)<[^>]+>", " ", body)
        body = html_mod.unescape(body)
    body = re.sub(r"[ \t\r]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n", body).strip()

    return f"[{title} | {url}]\n{body if full else body[:8000]}"


def fetch_page(
    url: str, *, full: bool = False, capture: dict[str, Any] | None = None,
) -> str:
    with observed_tool("fetch_page", stage="research", request={}):
        fixed = fixed_fetch(url, full=full, capture=capture)
        return fixed if fixed is not None else _fetch_page(url, full=full, capture=capture)


# 暴露给 LLM 的工具 schema(Anthropic tools 格式)
TOOLS = [
    {
        "name": "web_search",
        "description": "联网搜索。当问题涉及课件之外的知识、或需要最新实践/版本信息时使用。",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "搜索词,中文或英文均可"}},
            "required": ["query"],
        },
    },
    {
        "name": "read_notes",
        "description": "在学员的个人学习知识库(Obsidian 笔记)中检索。问题与其已学内容相关时使用。",
        "input_schema": {
            "type": "object",
            "properties": {"keyword": {"type": "string", "description": "关键词"}},
            "required": ["keyword"],
        },
    },
]


def emit_call(name: str, args: dict[str, Any]) -> None:
    """工具在飞提示(纯观测,不改执行):python -u 实时进任务日志,页面 JobFeed 可见。
    参数摘要取第一个值截断——够认出在干什么,不刷屏。"""
    val = next(iter(args.values()), "") if args else ""
    s = str(val).replace("\n", " ")
    print(f"  ↳ {name}({s[:60]}{'…' if len(s) > 60 else ''})", flush=True)


def execute_tool(name: str, args: dict[str, Any]) -> str:
    """工具派发:名字 → 函数。未知工具返回提示(不崩,模型会自我纠正)。"""
    emit_call(name, args)
    if name == "web_search":
        return web_search(args["query"])
    if name == "read_notes":
        return read_notes(args["keyword"])
    return f"(未知工具 {name})"
