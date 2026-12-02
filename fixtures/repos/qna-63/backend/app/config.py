from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The staff compare harness gives each /rag/compare call this long (§10.3).
HARNESS_CALL_LIMIT_S = 180
# Work on the query path that has no timeout of its own: the two short MySQL
# reads, query truncation, prompt building and token counting (§10.3).
QUERY_PATH_LOCAL_S = 3


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_ENV: str = "development"

    DATABASE_URL: str = "mysql+asyncmy://app_user:<PLACEHOLDER>@mysql:3306/qna"
    REDIS_URL: str = "redis://redis:6379/0"

    JWT_PRIVATE_KEY: str = ""
    JWT_PUBLIC_KEY: str = ""

    # Required for /auth/oauth2-callback to accept X-Auth-Request-* identity
    # headers. Unset (the default) means the callback refuses every request —
    # fail closed, since those headers are otherwise a trivial impersonation
    # vector for anyone with network access to this service. Set this to a
    # random secret and configure the same value in the OAuth2 reverse proxy
    # sitting in front of this service, which must strip any client-supplied
    # copy of this header and set its own.
    OAUTH2_PROXY_SHARED_SECRET: str = ""

    CORS_ORIGINS: str = (
        "http://localhost:8080,http://localhost:8000,http://localhost:5173"
    )
    FRONTEND_URL: str = "http://localhost:8080"

    # Bootstrap — set once to create the first admin; ignored once an admin exists
    ADMIN_USERNAME: str = ""
    ADMIN_PASSWORD: str = ""

    # Course grader account — base64 of a bcrypt hash published by course staff.
    # When set, startup keeps an ADMIN user named "grader" with this hash, so
    # staff can sign in to your deployment without you sharing a password.
    GRADER_PASSWORD_HASH: str = ""

    # --- RAG services (docs/design-rag.md §11, §12) ---
    INFINITY_URL: str = "http://infinity:7997"
    CHROMA_URL: str = "http://chroma:8000"
    # Baked into the image by backend/Dockerfile, one <model id>/tokenizer.json each.
    TOKENIZERS_DIR: str = "/opt/tokenizers"

    # --- Ingestion (T4; §8, §12). Query-path settings belong to T5 (§18.1). ---
    GITLAB_HOST: str = "git.doit.wisc.edu"
    # Runtime secret, .env only. SecretStr keeps it out of reprs and logs;
    # only the GIT_ASKPASS helper ever reads the value.
    GITLAB_TOKEN: SecretStr = SecretStr("")

    FETCH_MAX_BYTES: int = Field(default=5 * 1024 * 1024, gt=0)
    FETCH_TIMEOUT_S: float = Field(default=20, gt=0)
    CLONE_MAX_BYTES: int = Field(default=200 * 1024 * 1024, gt=0)
    CLONE_TIMEOUT_S: float = Field(default=120, gt=0)

    UPLOAD_MAX_REQUEST_BYTES: int = Field(default=20 * 1024 * 1024, gt=0)
    UPLOAD_MAX_TOTAL_BYTES: int = Field(default=50 * 1024 * 1024, gt=0)
    UPLOAD_MAX_FILE_BYTES: int = Field(default=10 * 1024 * 1024, gt=0)
    UPLOAD_MAX_ENTRIES: int = Field(default=500, gt=0)

    INFINITY_INGEST_TIMEOUT_S: float = Field(default=120, gt=0)
    INGEST_LIMITER_WAIT_S: float = Field(default=300, gt=0)
    INGEST_QUEUE_MAX: int = Field(default=2, ge=0)
    RAG_RETENTION_S: int = Field(default=600, gt=0)
    RAG_MAX_RETIRED_PER_PROFILE: int = Field(default=2, ge=1)

    # Default for a new profile's default_threshold (§8.6): the live-answer
    # threshold. 0.40 is calibrated for the MiniLM baseline on the evaluation
    # set (§12, §17.1); a profile on another embedding model needs its own
    # calibrated value. Existing profiles keep what they were created with.
    RAG_DEFAULT_THRESHOLD: float = Field(default=0.40, ge=0, le=1)
    # Historical Q&A pairs longer than this are skipped as oversized (§8.4).
    RAG_PAIR_MAX_TOKENS: int = Field(default=1500, gt=0)

    # --- Query path and generation (T5; §6.5, §6.8, §7.2, §10.3, §12) ---
    OLLAMA_URL: str = "http://ollama:11434"
    RAG_DEFAULT_GENERATION_MODEL: str = "qwen2.5:1.5b"
    # T5's baseline guardrail, verbatim (§7.1).
    RAG_DEFAULT_SYSTEM_PROMPT: str = (
        "Only use the information provided in the tagged context to answer "
        "questions. If the context does not contain enough information to "
        "answer, say so rather than guessing."
    )
    RAG_NUM_CTX: int = Field(default=4096, gt=0)
    RAG_NUM_PREDICT: int = Field(default=300, gt=0)
    RAG_SEED: int = 42
    # Retrieval and context selection (§7 steps 3 and 5, §7.4).
    RAG_TOP_K: int = Field(default=5, gt=0)
    RAG_CONTEXT_MAX_SOURCES: int = Field(default=3, gt=0)
    RAG_CONTEXT_MAX_TOKENS: int = Field(default=2048, gt=0)
    RAG_PROMPT_MARGIN_TOKENS: int = Field(default=64, ge=0)

    # Total wall-time bounds, enforced with asyncio.timeout (§6.8). The query
    # path calls, in order (§7, §10.3): Ollama /api/tags, Infinity /models,
    # the query embedding, the Chroma query, the limiter wait, generation.
    OLLAMA_TIMEOUT_S: float = Field(default=85, gt=0)
    LIVE_OLLAMA_TIMEOUT_S: float = Field(default=40, gt=0)
    # The two model checks are metadata listings with no inference, so they
    # get short bounds of their own (/rag/status treats ~2 s as down, §11).
    OLLAMA_TAGS_TIMEOUT_S: float = Field(default=3, gt=0)
    INFINITY_MODELS_TIMEOUT_S: float = Field(default=2, gt=0)
    # The query embedding. It must cover a cold model: on the VM a gte-Qwen2
    # query embed took 18.8 s after idle and 1.6 s warm (§10.3, §17.1).
    INFINITY_TIMEOUT_S: float = Field(default=25, gt=0)
    # 25 s doesn't cover every cold start (once, right after the backend was
    # recreated, it took longer), so the cold cost is paid outside requests:
    # at startup and then every interval, each served model that has been
    # idle that long embeds one short text, under the longer ping bound.
    # 0 disables it (keepwarm.py, §10.3 v0.13).
    RAG_KEEPWARM_INTERVAL_S: float = Field(default=60, ge=0)
    RAG_KEEPWARM_TIMEOUT_S: float = Field(default=120, gt=0)
    CHROMA_TIMEOUT_S: float = Field(default=5, gt=0)

    COMPARE_LIMITER_WAIT_S: float = Field(default=50, gt=0)
    LIVE_LIMITER_WAIT_S: float = Field(default=120, gt=0)
    RAG_CANCEL_MARGIN_S: float = Field(default=10, ge=0)
    COMPARE_DEADLINE_S: float = Field(default=175, gt=0)

    AI_ATTEMPT_TIMEOUT_S: float = Field(default=240, gt=0)
    AI_ATTEMPT_LEASE_S: float = Field(default=300, gt=0)
    AI_LOCK_WAIT_S: int = Field(default=10, gt=0)
    # Live answers (§6.4, §6.7): backlog of pending + running attempts per
    # process, and the sweeper that fails abandoned ones.
    AI_BACKLOG_MAX: int = Field(default=10, ge=0)
    AI_PENDING_MAX_AGE_S: float = Field(default=1800, gt=0)
    AI_SWEEP_INTERVAL_S: float = Field(default=60, gt=0)

    # Citation tickets and view sessions (§9.4).
    FILE_TICKET_TTL_S: int = Field(default=30, gt=0)
    FILE_VIEW_SESSION_S: int = Field(default=600, gt=0)
    # None: `Secure` when the request came over HTTPS (X-Forwarded-Proto from
    # our nginx). True/False force it. The documented deployment is plain HTTP,
    # where browsers drop Secure cookies (§9.4, v0.7).
    FILE_VIEW_COOKIE_SECURE: bool | None = None

    @field_validator("FILE_VIEW_COOKIE_SECURE", mode="before")
    @classmethod
    def _auto_cookie_secure(cls, value: object) -> object:
        # An empty or "auto" value in .env means: follow the request's scheme.
        if isinstance(value, str) and value.strip().lower() in ("", "auto"):
            return None
        return value

    @model_validator(mode="after")
    def _check_timing_invariants(self) -> "Settings":
        """Refuse to start when an override breaks a timing bound (§6.5, §6.8, §10.3)."""
        problems = []
        if self.COMPARE_LIMITER_WAIT_S < (
            self.LIVE_OLLAMA_TIMEOUT_S + self.RAG_CANCEL_MARGIN_S
        ):
            problems.append(
                "COMPARE_LIMITER_WAIT_S must be >= LIVE_OLLAMA_TIMEOUT_S"
                " + RAG_CANCEL_MARGIN_S (§6.8)"
            )
        # Every bounded call on the query path, in the order the pipeline
        # makes them; only the limiter wait and generation differ by mode.
        service_calls = (
            self.OLLAMA_TAGS_TIMEOUT_S
            + self.INFINITY_MODELS_TIMEOUT_S
            + self.INFINITY_TIMEOUT_S
            + self.CHROMA_TIMEOUT_S
        )
        compare_work = (
            service_calls
            + self.COMPARE_LIMITER_WAIT_S
            + self.OLLAMA_TIMEOUT_S
            + QUERY_PATH_LOCAL_S
        )
        # Each call's own timeout (503) must fire before the outer deadline
        # (504), and the deadline before the harness gives up.
        if not compare_work <= self.COMPARE_DEADLINE_S < HARNESS_CALL_LIMIT_S:
            problems.append(
                "need OLLAMA_TAGS_TIMEOUT_S + INFINITY_MODELS_TIMEOUT_S"
                " + INFINITY_TIMEOUT_S + CHROMA_TIMEOUT_S + COMPARE_LIMITER_WAIT_S"
                f" + OLLAMA_TIMEOUT_S + {QUERY_PATH_LOCAL_S} <= COMPARE_DEADLINE_S"
                f" < {HARNESS_CALL_LIMIT_S} (§10.3)"
            )
        if self.AI_ATTEMPT_TIMEOUT_S < (
            service_calls + self.LIVE_LIMITER_WAIT_S + self.LIVE_OLLAMA_TIMEOUT_S + 10
        ):
            problems.append(
                "AI_ATTEMPT_TIMEOUT_S must be >= OLLAMA_TAGS_TIMEOUT_S"
                " + INFINITY_MODELS_TIMEOUT_S + INFINITY_TIMEOUT_S + CHROMA_TIMEOUT_S"
                " + LIVE_LIMITER_WAIT_S + LIVE_OLLAMA_TIMEOUT_S + 10 (§6.5)"
            )
        if self.AI_ATTEMPT_LEASE_S < (
            self.AI_ATTEMPT_TIMEOUT_S + 2 * self.AI_LOCK_WAIT_S + 30
        ):
            problems.append(
                "AI_ATTEMPT_LEASE_S must be >= AI_ATTEMPT_TIMEOUT_S"
                " + 2 * AI_LOCK_WAIT_S + 30 (§6.5)"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def gitlab_token_configured(self) -> bool:
        return bool(self.GITLAB_TOKEN.get_secret_value())

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",")]

    @property
    def is_development(self) -> bool:
        return self.APP_ENV == "development"


settings = Settings()
