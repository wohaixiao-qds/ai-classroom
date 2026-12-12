from typing import Any, cast

import httpx
import pytest
from openai import APIStatusError
from pydantic import SecretStr

from app.backend import LLMError, NotConfigured
from app.config import Settings
from app.llm import RealBackend


class Client:
    def __init__(self, exception: Any) -> None:
        self.calls = 0
        self.chat = self
        self.completions = self
        self.exception = exception

    async def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        raise self.exception


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 404, 429])
async def test_http_errors_are_sanitized_and_not_retried(status: int) -> None:
    response = httpx.Response(
        status,
        request=httpx.Request("POST", "https://model.test/v1/chat/completions"),
        json={"error": {"message": "request rejected"}},
    )
    client = Client(
        APIStatusError("failure", response=cast(Any, response), body=response.json())
    )
    backend = RealBackend(
        Settings(
            llm_base_url="https://model.test/v1",
            llm_api_key=SecretStr("secret-test"),
            llm_model="model",
        ),
        client=client,
    )
    with pytest.raises(LLMError, match=f"HTTP {status}"):
        _ = [event async for event in backend.stream_text(kind="intent", system="", messages=[])]
    assert client.calls == 1
    assert "secret-test" not in str(client.exception)


@pytest.mark.asyncio
async def test_missing_configuration_reports_all_names() -> None:
    values: dict[str, Any] = {
        "_env_file": None,
        "llm_base_url": "",
        "llm_api_key": SecretStr(""),
        "llm_model": "",
    }
    backend = RealBackend(Settings(**values))
    with pytest.raises(NotConfigured) as caught:
        backend.ensure_configured()
    assert "LLM_BASE_URL" in str(caught.value)
    assert "LLM_MODEL" in str(caught.value)
    assert "LLM_API_KEY" in str(caught.value)


@pytest.mark.parametrize("missing", ["llm_base_url", "llm_api_key", "llm_model"])
def test_each_missing_model_setting_is_reported(missing: str) -> None:
    values: dict[str, Any] = {
        "llm_base_url": "https://model.test/v1",
        "llm_api_key": SecretStr("secret-test"),
        "llm_model": "model",
    }
    values[missing] = SecretStr("") if missing == "llm_api_key" else ""
    backend = RealBackend(Settings(**{"_env_file": None, **values}))
    with pytest.raises(NotConfigured) as caught:
        backend.ensure_configured()
    assert missing.upper() in str(caught.value)
    for configured in values.keys() - {missing}:
        assert configured.upper() not in str(caught.value)
