from fastapi import APIRouter, FastAPI

app = FastAPI(title="Viva")

api = APIRouter(prefix="/api")


@api.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Router owners add one include line each, e.g. api.include_router(repos.router).

app.include_router(api)
