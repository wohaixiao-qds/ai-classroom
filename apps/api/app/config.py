from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / "config/secrets.env", extra="ignore")
    app_mode: str = "real"
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    search_api_key: SecretStr = SecretStr("")
    anysearch_api_key: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")

    @property
    def missing(self) -> list[str]:
        values = [self.llm_base_url, self.llm_api_key.get_secret_value(), self.llm_model]
        return [
            name
            for name, value in zip(
                ["接口地址 LLM_BASE_URL", "密钥 LLM_API_KEY", "模型名 LLM_MODEL"],
                values,
                strict=True,
            )
            if not value.strip()
        ]
