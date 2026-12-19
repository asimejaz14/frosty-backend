from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = "development"
    api_prefix: str = "/api/v1"
    docs_enabled: bool = True

    # Postgres. For Supabase use the pooler connection string; when it is the
    # transaction pooler (port 6543) set DB_STATEMENT_CACHE_SIZE=0, because
    # prepared statements do not survive across pooled transactions.
    database_url: str = "postgresql://admin:admin@localhost:5432/frosty"
    db_pool_min: int = 2
    db_pool_max: int = 20
    db_statement_cache_size: int = 1024
    db_command_timeout: float = 30.0

    # JWT
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "frosty-pos"
    access_token_ttl_seconds: int = 3 * 24 * 3600
    refresh_token_ttl_seconds: int = 30 * 24 * 3600

    # "*" allows any origin (safe here: auth is a bearer header, not cookies).
    # Or a comma-separated list, e.g. "https://pos.example.com,http://localhost:3000".
    cors_origins: str = "*"

    # Sign-in throttling.
    login_max_failures: int = 5
    login_lock_seconds: int = 300
    login_ip_max_attempts: int = 30
    login_ip_window_seconds: int = 300

    @field_validator("api_prefix")
    @classmethod
    def _prefix(cls, v: str) -> str:
        return "/" + v.strip("/") if v.strip("/") else ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
