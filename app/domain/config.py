from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_DB = "postgresql+psycopg://uniblox:uniblox@localhost:5432"


class Settings(BaseSettings):
    """Read from environment variables, then from .env. Defaults match the local Docker DB."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = f"{LOCAL_DB}/uniblox"
    test_database_url: str = f"{LOCAL_DB}/uniblox_test"
    # n: a coupon becomes available after every nth placed order.
    coupon_every_n: int = Field(default=5, gt=0)
    # x: percent off for each generated coupon.
    coupon_percent_x: int = Field(default=10, ge=1, le=100)


@lru_cache
def get_settings() -> Settings:
    return Settings()
