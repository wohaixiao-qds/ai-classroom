from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("APP_MODE", "fake")
    monkeypatch.setenv("CLASSROOM_DB", str(tmp_path / "classroom.db"))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "classroom.db"
