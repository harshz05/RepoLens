import json
import logging
import os
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from packages.code_intel.embeddings.provider import get_embedding_provider
from packages.db.jobs import job_setting
from packages.db.session import check_database, engine, production, start_runtime
from apps.api.app.api.v1.repositories import router as repositories_router
from apps.api.app.api.v1.impact import router as impact_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    if production():
        get_embedding_provider()
        job_setting("REPOLENS_QUEUE_CAPACITY", 32, 1, 10_000)
        job_setting("REPOLENS_JOB_MAX_ATTEMPTS", 3, 1, 10)
    await start_runtime()
    try:
        yield
    finally:
        await engine.dispose()

app = FastAPI(
    title="RepoLens API",
    description="AI Codebase Intelligence Platform API Gateway",
    version="1.0.0",
    lifespan=lifespan,
)

# Configure CORS: explicit origin allow-list (comma-separated env var).
# A wildcard origin combined with credentials is unsafe (and flagged by RepoLens' own SEC-007 rule).
CORS_ORIGINS = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "" if production() else
                      "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if o.strip()
]
if production() and any(not origin.startswith("https://") or "*" in origin for origin in CORS_ORIGINS):
    raise RuntimeError("Production CORS requires explicit HTTPS origins")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

app.include_router(repositories_router, prefix="/api/v1")
app.include_router(impact_router, prefix="/api/v1")


@app.middleware("http")
async def request_log(request: Request, call_next):
    request_id = uuid4().hex
    started = perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        logging.getLogger("uvicorn.error").error(json.dumps({
            "event": "request_error", "request_id": request_id, "error_type": type(exc).__name__,
        }))
        response = JSONResponse({"detail": "Internal server error", "request_id": request_id}, status_code=500)
    response.headers["X-Request-ID"] = request_id
    if request.url.path not in {"/health/live", "/health/ready"}:
        logging.getLogger("uvicorn.error").info(json.dumps({
            "event": "request", "request_id": request_id, "method": request.method,
            "route": getattr(request.scope.get("route"), "path", None),
            "status": response.status_code, "response_start_ms": round((perf_counter() - started) * 1000, 1),
        }))
    return response


@app.get("/health/live")
async def liveness():
    return {"status": "alive", "scope": "api_process"}


@app.get("/health/ready")
async def readiness():
    try:
        await check_database()
    except Exception:
        return JSONResponse({"status": "unavailable", "scope": "api_database"}, status_code=503)
    return {"status": "ready", "scope": "api_database"}


@app.get("/")
async def root():
    ready = await readiness()
    if isinstance(ready, JSONResponse):
        return ready
    return {"status": "healthy", "scope": "api_database", "service": "RepoLens API Gateway", "version": "1.0.0"}
