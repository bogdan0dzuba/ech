import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from echo_api import api_routes, auth_routes
from echo_api.config import get_settings

get_settings()  # неверная настройка (например, версия согласия) останавливает запуск, а не каждый вход
app = FastAPI(title="Echo AI", docs_url=None, redoc_url=None, openapi_url=None)

_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def guard(request: Request, call_next):
    """CSRF: изменяющие запросы только с Origin кабинета. Ответы входа и API не кэшируются."""
    path = request.url.path
    if request.method in _UNSAFE and path.startswith(("/api/", "/auth/")):
        if request.headers.get("origin") != get_settings().app_origin:
            return JSONResponse({"error": "forbidden_origin"}, status_code=403)
    response = await call_next(request)
    if path.startswith(("/api/", "/auth/")):
        response.headers["Cache-Control"] = "no-store"
    return response


# CORS добавляется последним, поэтому стоит снаружи и отвечает на предзапросы до проверки Origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().app_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(auth_routes.router)
app.include_router(api_routes.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": os.getenv("ECHO_VERSION", "development")}
