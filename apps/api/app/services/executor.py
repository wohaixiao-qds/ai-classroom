"""后台任务执行器(M5):把课表按钮的意图真正跑起来。

子进程隔离(--reload 的 dev server 里 spawn 出去,崩不牵连 API),
日志落 data/logs/,状态回写 catalog_actions(job_runner 负责)。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.catalog_store import _conn, latest_job, set_status
from app.core.config import settings


def start_harness_step(
    plan: dict[str, Any], *, idempotency_key: str,
    research_inputs: dict[str, Any] | None = None, ledger_root: Path | None = None,
    run_to_preview: bool = False,
) -> dict[str, Any]:
    """Claim once, register the real child PID, then hand off its write capability."""
    from app.core import harness_store
    from app.services import harness_runtime as runtime

    if (not isinstance(idempotency_key, str) or not idempotency_key.strip()
            or type(run_to_preview) is not bool):
        raise runtime.RecoveryPlanError(
            "Worker requires an explicit request key and execution mode")
    work = runtime.next_dispatchable_work_item(plan)
    if work["kind"] not in {"research", "plan", "section", "final_review", "publication_preview"}:
        raise runtime.RecoveryPlanError("No Harness worker for the selected kind")
    if work["kind"] == "research" and (not isinstance(research_inputs, dict)
            or set(research_inputs) != {"topic", "subtopic", "context"}
            or not all(isinstance(research_inputs[key], str) and research_inputs[key].strip()
                       for key in ("topic", "subtopic"))
            or not isinstance(research_inputs["context"], dict)):
        raise runtime.RecoveryPlanError("Research dispatch requires explicit scoped inputs")
    try:
        scoped_inputs = json.dumps(research_inputs, ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError) as error:
        raise runtime.RecoveryPlanError("Worker inputs must be finite JSON data") from error
    if len(scoped_inputs) + len(json.dumps(plan, ensure_ascii=False).encode()) > 990_000:
        raise runtime.RecoveryPlanError("Harness handoff inputs are too large")
    data_root = settings.data_dir.resolve()
    root = (ledger_root or data_root / "harness-ledgers").resolve()
    if (harness_store._DB != data_root / "classroom.db"
            or harness_store._ARTIFACT_ROOT != data_root / "harness-artifacts"):
        raise runtime.RecoveryPlanError("Worker requires explicit matching Store data roots")
    request_key = hashlib.sha256(json.dumps({"request_key": idempotency_key,
        "research_inputs": research_inputs, "run_to_preview": run_to_preview},
        sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    try:
        execution = runtime.start_planned_attempt(plan, work["work_item_id"],
            idempotency_key=f"worker:{request_key}", ledger_root=root, defer_pid_registration=True)
    except Exception as error:
        # A pre-claim failure has no Attempt log yet. Keep its traceback, but
        # never log the request payload or the owner's write capability.
        try:
            with (data_root / "harness-dispatch-errors.log").open("a") as log:
                traceback.print_exception(error, file=log)
        except OSError:
            pass
        raise
    if isinstance(execution, runtime.ExistingAttempt):
        return {"created": False, "attempt": execution.attempt}
    identity = execution.identity
    payload = {"schema_version": 1, "attempt_id": identity.attempt_id,
               "owner_token": execution.owner_token, "plan": plan,
               "research_inputs": research_inputs}
    message = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(message) > 1_000_000:
        execution._settle("interrupted", {"stop_code": "handoff_payload_too_large"})
        raise runtime.RecoveryPlanError("Harness handoff payload is too large")
    environment = os.environ.copy()
    for name, path in {"DATA_DIR": data_root, "COURSES_DIR": settings.courses_dir,
                       "TRACES_DIR": settings.traces_dir, "KB_DIR": settings.kb_dir,
                       "HARNESS_LEDGER_ROOT": root}.items():
        environment[name] = str(path.resolve())
    log_path = data_root / "harness-logs" / identity.task_id / f"{identity.attempt_id}.log"
    proc: subprocess.Popen[bytes] | None = None
    go_started = False
    try:
        # Persist the zero-use ledger before launching. A proven failure before
        # GO must remain resumable rather than appear to have lost its ledger.
        if execution.ledger.fingerprint == "missing":
            execution.ledger.save()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("xb") as log:
            proc = subprocess.Popen(  # noqa: S603 fixed self-owned entry; capability only on stdin
                [sys.executable, "-u", "-m", "app.job_runner", "--harness-step",
                 identity.task_id, identity.attempt_id] if not run_to_preview else
                [sys.executable, "-u", "-m", "app.job_runner", "--harness-run",
                 identity.task_id, identity.attempt_id],
                cwd=str(Path(__file__).resolve().parents[2]), env=environment,
                stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True)
        harness_store.bind_attempt_pid(attempt_id=identity.attempt_id,
            owner_token=execution.owner_token, pid=proc.pid)
        assert proc.stdin is not None
        go_started = True
        proc.stdin.write(message)
        proc.stdin.close()
        return {"created": True, "attempt": harness_store.get_attempt_by_idempotency_key(
            identity.task_id, execution.attempt["idempotency_key"]), "log_path": str(log_path)}
    except BaseException as error:
        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
        # Launch failures occur before the child can write its own traceback.
        # Record the exception without the handoff payload or owner capability.
        try:
            with log_path.open("a") as log:
                traceback.print_exception(error, file=log)
        except OSError:
            pass  # Diagnostic I/O must not prevent the existing settlement.
        if not go_started:
            # Nothing received execution authority, so no request reservation can
            # exist. An ambiguous pipe failure after GO remains inspectable.
            execution._settle("interrupted", {"stop_code": "worker_launch_failed"})
        raise


def _harness_process_state(attempt: dict[str, Any]) -> str:
    """Distinguish confirmed death, our exact worker and an unprovable PID identity."""
    from app.core import harness_store

    pid = attempt.get("pid")
    if type(pid) is not int or pid <= 1:
        return "unknown"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except PermissionError:
        return "unknown"
    try:
        result = subprocess.run(  # noqa: S603 fixed read-only process identity query
            ["ps", "-p", str(pid), "-o", "stat=,command="],
            capture_output=True, text=True, check=False, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    parts = result.stdout.strip().split(maxsplit=1)
    if result.returncode != 0 or len(parts) != 2:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return "dead"
        return "unknown"
    if parts[0].startswith("Z"):
        return "dead"
    # A chain retains its launch argv while subsequent WorkItems obtain their
    # own Attempt. Match the recorded launch PID and immutable Task/Revision/
    # BudgetRun, without treating an arbitrary reused PID as our process.
    candidates = harness_store.get_runtime_snapshot(attempt["task_id"])["attempts"]
    suffixes = {f"-m app.job_runner --harness-step {attempt['task_id']} {attempt['attempt_id']}"}
    suffixes.update(f"-m app.job_runner --harness-run {attempt['task_id']} {row['attempt_id']}"
        for row in candidates if row["pid"] == pid
        and row["revision_id"] == attempt["revision_id"]
        and row["budget_run_id"] == attempt["budget_run_id"])
    return "running" if any(parts[1].endswith(suffix) for suffix in suffixes) else "unknown"


def reconcile_harness_worker(
    task_id: str, attempt_id: str, *, expected_owner_epoch: int,
    ledger_root: Path | None = None,
) -> dict[str, Any]:
    """Explicitly reconcile a dead child; normal status reads never resume work."""
    from app.core import harness_store
    from app.services import harness_runtime as runtime

    attempt = harness_store.get_attempt(attempt_id)
    if attempt["task_id"] != task_id or attempt["owner_epoch"] != expected_owner_epoch:
        raise harness_store.HarnessConflict("Interrupted worker identity changed")

    def require_dead() -> None:
        if _harness_process_state(attempt) != "dead":
            raise runtime.RecoveryPlanError("Worker death is unproven; inspect the process")

    settled = runtime.reconcile_interrupted_harness_attempt(task_id=task_id,
        attempt_id=attempt_id, expected_owner_epoch=expected_owner_epoch,
        require_worker_dead=require_dead, ledger_root=ledger_root)
    return {"created": settled.pop("created"), "attempt": settled}


def cancel_harness_task(
    *, task_id: str, expected_revision_id: str, expected_owner_epoch: int,
) -> dict[str, Any]:
    """Revoke authority before best-effort signalling; cancellation is terminal."""
    from app.core import harness_store

    snapshot = harness_store.get_runtime_snapshot(task_id)
    owner = snapshot["task"].get("owner_attempt_id")
    attempt = next((a for a in snapshot["attempts"] if a["attempt_id"] == owner), None)
    result = harness_store.cancel_harness_task(task_id=task_id,
        expected_revision_id=expected_revision_id, expected_owner_epoch=expected_owner_epoch)
    state, sent = "no_owner", False
    if attempt is not None:
        state = _harness_process_state(attempt)
        if state == "running":
            try:
                if os.getpgid(attempt["pid"]) == attempt["pid"]:
                    os.killpg(attempt["pid"], signal.SIGTERM)
                    sent = True
            except ProcessLookupError:
                state = "dead"
            except PermissionError:
                state = "unknown"
    return result | {"process_state": state, "signal_sent": sent}


def log_path_for(kind: str, target: str, action_id: int | None = None) -> Path:
    """任务日志路径(单一事实源):routes/jobs.py 的 tail 端点与 start_job 共用,杜绝漂移。"""
    log_dir: Path = settings.data_dir / "logs"
    safe = re.sub(r"[^\w-]+", "-", target)[:40] or "job"
    if action_id is None:
        row = latest_job(kind, target)
        action_id = int(row["id"]) if row else None
    if action_id is None:
        return log_dir / f"{kind}-{safe}.log"  # 旧手动任务兼容
    suffix = hashlib.sha256(target.encode()).hexdigest()[:10]
    return log_dir / f"{kind}-{safe}-{suffix}-{action_id}.log"


def start_job(kind: str, target: str, *, action_id: int | None = None) -> str:
    """派一个后台子进程跑备课/调研,返回日志路径。"""
    row = latest_job(kind, target)
    if action_id is None and row:
        action_id = int(row["id"])
    log_path = log_path_for(kind, target, action_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, "-u", "-m", "app.job_runner", kind, target]
    if action_id is not None:
        args.append(str(action_id))
    from app.services.cost_legacy_jobs import pause_dispatch

    cost_error = None
    try:
        # Spawn + PID registration is atomic against stop/delete. A cancelled
        # queued attempt must never start later and recreate discarded files.
        with _conn() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT id,status FROM catalog_actions WHERE kind=? AND target=?"
                " ORDER BY id DESC LIMIT 1", (kind, target),
            ).fetchone()
            if action_id is not None and (
                not current or current["id"] != action_id
                or current["status"] not in ("queued", "running")
            ):
                raise ValueError("任务已停止、删除或被新尝试替代，拒绝启动旧进程")
            cost_error = pause_dispatch(kind, target, action_id, connection=connection)
            if cost_error is None:
                with log_path.open("w", encoding="utf-8") as log:
                    proc = subprocess.Popen(  # noqa: S603 固定参数调用自家模块
                        args, cwd=str(settings.courses_dir.parent),
                        stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    )
                log_path.with_suffix(".pid").write_text(str(proc.pid), encoding="utf-8")
                if action_id is not None:
                    connection.execute("UPDATE catalog_actions SET status='running' WHERE id=?",
                                       (action_id,))
    except OSError as exc:
        set_status(target, "failed", f"任务进程启动失败: {exc}", action_id=action_id)
        raise
    if cost_error is not None:
        raise cost_error  # durable blocked receipt/catalog status have already committed
    return str(log_path)


def reconcile_job(kind: str, target: str) -> None:
    """重试入口校正异常退出的旧任务;刚入队未登记 PID 的窗口保留 30 秒。"""
    row = latest_job(kind, target)
    if not row or row["status"] not in ("queued", "running"):
        return
    path = log_path_for(kind, target, int(row["id"])).with_suffix(".pid")
    if path.exists():
        if process_alive(kind, target, int(row["id"])):
            return
        path.unlink(missing_ok=True)
    elif (datetime.now() - datetime.fromisoformat(row["created_at"])).total_seconds() < 30:
        return
    set_status(target, "failed", "任务进程已中断,再次提交将恢复绑定产物", action_id=int(row["id"]))


def cancel_job(kind: str, target: str) -> dict[str, object]:
    """手动取消:SIGTERM 进程组 → job_runner 保留产物并置 cancelled。

    返回 {cancelled, note};进程已不在(自然结束)时如实说明。"""
    row = latest_job(kind, target)
    if not row:
        return {"cancelled": False, "note": "任务不存在"}
    if row["status"] not in ("queued", "running"):
        return {"cancelled": False, "note": "该执行尝试已结束"}
    action_id = int(row["id"]) if row else None
    from app.services.cost_legacy_jobs import cancel as cancel_cost_job

    cancel_cost_job(kind, target, action_id)
    pid_path = log_path_for(kind, target, action_id).with_suffix(".pid")
    if not pid_path.exists():
        set_status(target, "cancelled", "已停止，保留有效产物", action_id=action_id)
        return {"cancelled": True, "note": "已停止，未登记运行进程", "action_id": action_id}
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except ValueError:
        set_status(target, "cancelled", "PID 登记无效，已停止任务写入", action_id=action_id)
        return {"cancelled": True, "note": "PID 登记无效，未发送信号", "action_id": action_id}
    if not _owns_process(pid, kind, target, action_id):
        set_status(target, "cancelled", "原任务进程已退出，未向其他进程发送信号",
                   action_id=action_id)
        pid_path.unlink(missing_ok=True)
        return {"cancelled": True, "note": "原任务进程已退出", "action_id": action_id}
    set_status(target, "cancelled", "正在停止，保留有效产物", action_id=action_id)
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)  # start_new_session → 独立进程组
        return {"cancelled": True, "note": f"已向进程组 {pid} 发送 SIGTERM",
                "action_id": action_id}
    except ProcessLookupError:
        pid_path.unlink(missing_ok=True)
        return {"cancelled": False, "note": "进程已不在(可能自然结束),已清理 PID 登记"}


def process_alive(kind: str, target: str, action_id: int | None = None) -> bool:
    """只检查本次执行登记的进程；用于停止后继续/删除的互斥。"""
    path = log_path_for(kind, target, action_id).with_suffix(".pid")
    if not path.exists():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
        if pid <= 1:
            return False
        os.kill(pid, 0)
        return _owns_process(pid, kind, target, action_id)
    except (ProcessLookupError, ValueError):
        return False


def _owns_process(pid: int, kind: str, target: str, action_id: int | None) -> bool:
    """PID 可被操作系统复用；发信号前核对执行入口和完整任务标识。"""
    if pid <= 1:
        return False
    result = subprocess.run(  # noqa: S603 固定只读系统命令
        ["ps", "-p", str(pid), "-o", "stat=,command="], capture_output=True, text=True,
        check=False, timeout=2,
    )
    process_info = result.stdout.strip().split(maxsplit=1)
    if result.returncode != 0 or len(process_info) != 2 or process_info[0].startswith("Z"):
        return False
    command = process_info[1]
    expected = f"-m app.job_runner {kind} {target}"
    if action_id is not None:
        expected += f" {action_id}"
    return command.endswith(expected)
