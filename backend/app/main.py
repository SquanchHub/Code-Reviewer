from fastapi import APIRouter, FastAPI

from app.auth.errors import install_error_handler
from app.routers import admin, auth, instructor, me, report, repos, sessions

app = FastAPI(title="Viva")
install_error_handler(app)

api = APIRouter(prefix="/api")


@api.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Router owners add one include line each, e.g. api.include_router(repos.router).
api.include_router(auth.router)
api.include_router(me.router)
api.include_router(repos.router)
api.include_router(report.router)
api.include_router(sessions.router)
api.include_router(instructor.router)
api.include_router(admin.router)

app.include_router(api)
