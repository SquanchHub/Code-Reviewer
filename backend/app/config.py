"""Runtime settings, read from the environment (or a local, git-ignored .env).

Defaults are for local development and tests only. Real values, including every
secret, live in the VM's /opt/viva/.env and never in git.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DATABASE_URL: str = "sqlite:///./viva-dev.db"
    # "mock" everywhere except the A-6 smoke test, eval runs, the video and the expo.
    MODEL_PROVIDER: str = "mock"
    # No default secret: auth (V-2) must refuse to issue tokens while this is empty.
    JWT_SECRET: str = ""
    # Shared password of the synthetic demo accounts (app.seed, V-3). Never committed.
    SEED_PASSWORD: str = ""
    UPLOAD_DIR: str = "./var/uploads"
    MODEL_LOG_PATH: str = "./var/model-log.jsonl"
    COOKIE_SECURE: bool = False
    # Placeholder; Arjun pins the exact Flash version in A-6.
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GCP_PROJECT: str = ""
    GCP_LOCATION: str = "us-central1"


@lru_cache
def get_settings() -> Settings:
    return Settings()
