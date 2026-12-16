from functools import lru_cache
from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Order Management API"
    database_url: str = "postgresql+psycopg://orders:orders@localhost:5432/orders"
    jwt_secret_key: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "order-management-api"
    jwt_audience: str = "order-management-api-clients"
    worker_enabled: bool = True
    public_demo: bool = False
    public_demo_database: str | None = None
    warehouse_mock_failures: int = Field(default=0, ge=0, le=12)
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30
    cors_origins: list[str] = ["http://localhost:3000"]
    trusted_hosts: list[str] = ["localhost", "127.0.0.1", "testserver"]

    @model_validator(mode="after")
    def require_separate_public_demo_database(self) -> Self:
        if self.public_demo:
            url = make_url(self.database_url)
            if (
                url.get_backend_name() != "postgresql"
                or not self.public_demo_database
                or not self.public_demo_database.endswith("_demo")
                or url.database != self.public_demo_database
            ):
                raise ValueError("Public demo requires an explicitly named *_demo database.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
