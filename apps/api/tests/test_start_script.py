import os
import shutil
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "start.sh"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def run_with_occupied_port(tmp_path: Path, occupied: str) -> None:
    script = tmp_path / "start.sh"
    shutil.copyfile(SCRIPT, script)
    script.chmod(0o755)
    api_port, web_port = free_port(), free_port()
    port = api_port if occupied == "api" else web_port
    other = web_port if occupied == "api" else api_port
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        result = subprocess.run(
            [str(script), "all"],
            cwd=tmp_path,
            env={
                **os.environ,
                "API_PORT": str(port if occupied == "api" else other),
                "WEB_PORT": str(port if occupied == "web" else other),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert f"端口 {port} 已被占用" in result.stdout
        assert not (tmp_path / ".run").exists()
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            connection, _ = listener.accept()
            connection.close()


def test_api_port_conflict_does_not_stop_listener_or_create_files(tmp_path: Path) -> None:
    run_with_occupied_port(tmp_path, "api")


def test_web_port_conflict_does_not_stop_listener_or_create_files(tmp_path: Path) -> None:
    run_with_occupied_port(tmp_path, "web")
