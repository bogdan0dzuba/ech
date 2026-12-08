import os

from fastapi import FastAPI

app = FastAPI(title="Echo AI", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": os.getenv("ECHO_VERSION", "development")}
