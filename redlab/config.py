from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+psycopg://redlab:redlab@postgres:5432/redlab"
    redis_url: str = "redis://redis:6379/0"
    target_base_url: str = "http://juice-shop:3000"
    openai_api_key: str = ""
    openai_base_url: str = ""
    model_name: str = "gpt-4o-mini"
    max_agent_turns: int = 12
    http_timeout_seconds: int = 8


settings = Settings()
