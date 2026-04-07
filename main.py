"""
main.py — FastAPI application assembly and startup.

Mounting order matters:
  Admin routes (/admin/*) are registered BEFORE the catch-all proxy route.
  FastAPI evaluates routes in registration order, so if the proxy's /{path}
  were first, it would match /admin/login and try to proxy it to Ollama.

Static files:
  The admin HTML is served at GET /admin — a single-page app that calls the
  /admin/* API endpoints. We serve it directly from FastAPI (via FileResponse)
  rather than a separate web server, keeping deployment simple.
"""

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from app.admin import router as admin_router
from app.config import get_settings
from app.database import init_db
from app.proxy import router as proxy_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context: code before yield runs at startup, after yield at shutdown.
    This replaced the old @app.on_event("startup") decorator in FastAPI 0.95+.
    """
    settings = get_settings()
    settings.validate()          # Hard-fail if config is incomplete
    await init_db()              # Create tables if they don't exist
    print(f"[startup] Ollama target : {settings.ollama_url}")
    print(f"[startup] Database      : {settings.db_path}")
    print(f"[startup] Admin panel   : http://0.0.0.0:{settings.port}/admin")
    yield
    print("[shutdown] Goodbye.")


app = FastAPI(
    title="LLM Proxy",
    description="Authenticated streaming proxy for Ollama with admin key management.",
    version="2.0.0",
    lifespan=lifespan,
    # Disable docs in production — they expose your API surface
    docs_url=None,
    redoc_url=None,
)


# ── Health check (no auth required — used by load balancers / uptime monitors) ──
@app.get("/health")
async def health():
    return {"status": "ok"}


# ── Admin panel HTML (serves the SPA) ──────────────────────────────────────────
STATIC_DIR = Path(__file__).parent.parent / "static"

@app.get("/admin", include_in_schema=False)
@app.get("/admin/", include_in_schema=False)
async def admin_ui():
    return FileResponse(STATIC_DIR / "admin.html")


# ── Admin API routes (/admin/login, /admin/keys, etc.) ─────────────────────────
app.include_router(admin_router)

# ── Proxy catch-all — MUST be last so admin routes take priority ────────────────
app.include_router(proxy_router)


# ── Global error handler — return JSON instead of HTML for all errors ───────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={"error": "Internal proxy error.", "detail": str(exc)},
    )


if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=settings.port,
        log_level="warning",
        reload=False,
    )
