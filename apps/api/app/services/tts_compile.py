"""课件音频编译 + 发布(M3)——确定性编译器,不是 agent 工具。

按图纸判据「需要再决策才进循环」:TTS 无模型决策,是纯编译步骤
(设计方案 §四的「编译器:CSL → 音频」)。逻辑源自 P1 scripts/tts_gen.py,
收编为进程内服务供备课管线收尾自动调用;CLI 保留为薄壳。

发布(publish_courses):课件+音频同步到前端 vite public——
手动同步是坑(实测踩过:agent 写了后端,前端 404),管线必须自动做。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app.core.artifacts import artifact_lock, atomic_bytes, atomic_json, confined_path, course_path
from app.core.config import settings
from app.core.cost_runtime import controlled, stop
from app.schemas.csl import Course
from app.tts.edge import EdgeTTSProvider
from app.tts.provider import TTSProvider


async def _gen(provider: TTSProvider, path: Path) -> tuple[int, int]:
    """为课件每句讲稿生成 mp3,路径回写 audio 字段。断点续跑;连续 3 失败止损。"""
    course = Course.model_validate_json(path.read_text(encoding="utf-8"))
    audio_dir = path.parent / "audio" / course.id
    audio_dir.mkdir(parents=True, exist_ok=True)

    done = fail = 0
    stop = False
    for page in course.pages:
        if stop:
            break
        for i, sent in enumerate(page.script):
            if sent.audio and (audio_dir / Path(sent.audio).name).exists():
                continue  # 断点续跑:已有音频跳过
            out = audio_dir / f"{page.id}-s{i}.mp3"
            try:
                await provider.synthesize(sent.text, out)
            except RuntimeError as e:
                fail += 1
                print(f"  ❌ {page.id} s{i}: {e}")
                if fail >= 3:
                    print("连续失败过多,停止(大概率 403/限流,稍后续跑或换 provider)")
                    stop = True
                continue
            sent.audio = str(out.relative_to(path.parent))
            done += 1

    atomic_json(path, course.model_dump(mode="json"))
    return done, fail


def compile_course_audio(course_id: str, provider: TTSProvider | None = None) -> tuple[int, int]:
    """编译一门课的音频(入口)。返回 (新生成数, 失败数)。"""
    path = course_path(settings.courses_dir, course_id)
    if json.loads(path.read_text(encoding="utf-8")).get("version") == 2:
        print(f"↩ {course_id}: v2 书页课件无音频(P6 拍板 TTS 砍留位),跳过编译")
        return (0, 0)
    if controlled():
        raise stop(
            "legacy_tts_handoff_required",
            "旧音频编译尚未接入统一账务，已暂停；需先补齐稳定 job 归属和必要工作计划",
        )
    return asyncio.run(_gen(provider or EdgeTTSProvider(), path))


def publish_courses(course_id: str | None = None) -> None:
    """发布确切的已审快照;单课仅处理该课及显式引用的资源。"""
    from app.core.job_progress import ensure_job_active
    from app.core.job_store import incomplete_course_ids
    from app.services.publication import PublicationBlocked, assert_publishable

    dst = settings.web_public_courses
    pending = incomplete_course_ids()
    pending.discard(course_id or "")
    sources = ([course_path(settings.courses_dir, course_id)] if course_id is not None
               else sorted(settings.courses_dir.glob("*.csl.json")))
    for path in sources:
        cid = path.name.removesuffix(".csl.json")
        if cid in pending:
            continue
        try:
            source = course_path(settings.courses_dir, cid)
            with artifact_lock(source):
                snapshot = source.read_bytes()
                course = json.loads(snapshot)
                if not isinstance(course, dict) or course.get("id") != cid:
                    raise PublicationBlocked("发布被拦截:课件id与文件名不一致")
                assert_publishable(course)

                def verify_snapshot(course: dict[str, Any] = course, source: Path = source,
                                    snapshot: bytes = snapshot) -> None:
                    assert_publishable(course)
                    if source.read_bytes() != snapshot:
                        raise PublicationBlocked("发布被拦截:源课件已变化,请重新审查当前版本")
                    ensure_job_active()

                resources = _publication_resources(course)
                captured = {name: confined_path(settings.courses_dir, name).read_bytes()
                            for name in resources}
                verify_snapshot()
                for name, data in captured.items():
                    target = confined_path(dst, name)
                    if target.exists() and target.read_bytes() != data:
                        raise PublicationBlocked("发布被拦截:共享资源内容冲突,请使用独立资源名")
                    atomic_bytes(target, data, before_commit=verify_snapshot)
                atomic_bytes(course_path(dst, cid), snapshot, before_commit=verify_snapshot)
        except (PublicationBlocked, ValueError, OSError):
            if course_id is not None:
                raise
            continue
    print(f"✅ 已发布到前端: {dst}")


def _publication_resources(course: dict[str, Any]) -> set[str]:
    resources: set[str] = set()
    for page in course.get("pages", []):
        content = page.get("content", {})
        if content.get("kind") == "diagram" and content.get("asset"):
            asset = str(content["asset"])
            resources.add(asset if asset.startswith("assets/") else f"assets/{asset}")
        for sentence in page.get("script", []):
            if sentence.get("audio"):
                audio = str(sentence["audio"])
                if not audio.startswith("audio/"):
                    raise ValueError("音频资源必须位于audio目录")
                resources.add(audio)
    return resources
