import asyncio
from contextlib import asynccontextmanager, suppress

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from .common.exceptions import register_exception_handlers
from .common.logging import configure_logging
from .common.rate_limit import limiter
from .config import settings
from .redis_client import close_redis, get_redis
from .routers import admin, auth, health, qa, rag
from .services.bootstrap import bootstrap_admin
from .services.rag import attempts, ingestion, keepwarm, prompt

configure_logging()
logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Only whether the GitLab token is set, never the value (design-rag.md §8.2).
    logger.info(
        "startup",
        env=settings.APP_ENV,
        gitlab_token_configured=settings.gitlab_token_configured,
    )
    # Refuse to start if the empty prompt can't fit num_ctx (design-rag.md §7.4).
    prompt.check_startup_budget()
    await get_redis()
    await bootstrap_admin()
    # Single process: runs left pending/running belonged to this process's
    # old queue (design-rag.md §8.6). Best effort if Chroma is down.
    await ingestion.startup()
    # Live answers (design-rag.md §6.7): attempts left pending/running belonged
    # to the previous process; the sweeper is required (it also releases
    # reservations whose background task never started).
    await attempts.recover_at_startup()
    sweeper = asyncio.create_task(attempts.sweeper_loop())
    # Its first pass runs now, so a recreated backend warms Infinity's models
    # before the first query meets them cold (design-rag.md §10.3).
    warmer = asyncio.create_task(keepwarm.keepwarm_loop())
    yield
    logger.info("shutdown")
    for task in (sweeper, warmer):
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    await ingestion.shutdown()
    await close_redis()


app = FastAPI(
    title="QnA API",
    version="1.0.0",
    docs_url="/api/docs" if settings.is_development else None,
    redoc_url="/api/redoc" if settings.is_development else None,
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)

app.include_router(health.router, prefix="/api")
app.include_router(auth.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
app.include_router(qa.router, prefix="/api")
app.include_router(rag.router, prefix="/api")
