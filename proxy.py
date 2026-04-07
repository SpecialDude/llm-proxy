"""
proxy.py — the core streaming proxy, now with API key authentication.

The flow is:
  1. FastAPI calls require_api_key() — if the key is missing/invalid,
     the dependency raises 401 before our handler even runs.
  2. We log the request (method, path, key name, body size) to stdout.
  3. We forward the request to Ollama and stream the response back.

Logging:
  We write to stdout rather than a file here — Docker/systemd captures stdout
  and you can view it with `docker logs` or `journalctl`. A sidecar log
  aggregator (Loki, Datadog, etc.) then picks it up without the app needing
  to know about the log destination. This is the 12-Factor App approach:
  logs are a stream, not a file the app manages itself.
  The request body is still written to a log file if LOG_FILE is set in .env.
"""

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from typing import Annotated

from app.auth import require_api_key
from app.config import get_settings
from app.database import ApiKey

router = APIRouter(tags=["proxy"])

LOG_FILE = os.getenv("LOG_FILE", "")   # optional: write bodies to a file too

HOP_BY_HOP = frozenset({
    "host", "content-length", "transfer-encoding", "connection",
    "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "upgrade",
})


def _log_stdout(method: str, path: str, key_name: str, body_size: int) -> None:
    ts = datetime.now().isoformat(timespec="milliseconds")
    print(f"[{ts}] {method} {path}  key={key_name!r}  body={body_size}B", flush=True)


def _write_body_log(method: str, path: str, key_name: str, body: bytes) -> None:
    """Optional: append full body to a log file (blocking — called via to_thread)."""
    ts = datetime.now().isoformat(timespec="milliseconds")
    try:
        body_text = json.dumps(json.loads(body), indent=2, ensure_ascii=False)
    except Exception:
        body_text = body.decode("utf-8", errors="replace")

    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"\n{'─'*70}\n")
        f.write(f"  {ts}  {method} {path}  key={key_name!r}\n")
        f.write(body_text + "\n")


@router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
)
async def proxy(
    request: Request,
    path: str,
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> Response:
    settings = get_settings()

    body = await request.body()

    # Structured log to stdout (always)
    _log_stdout(request.method, "/" + path, api_key.name, len(body))

    # Optional full-body log to file
    if LOG_FILE:
        await asyncio.to_thread(
            _write_body_log, request.method, "/" + path, api_key.name, body
        )

    # Build target URL
    target_url = f"{settings.ollama_url}/{path}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    forward_headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in HOP_BY_HOP
    }
    # Strip the client's API key before forwarding — Ollama doesn't use it
    forward_headers.pop("authorization", None)
    forward_headers.pop("x-api-key", None)

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=10.0, read=600.0, write=30.0, pool=10.0)
    )

    try:
        llm_request = client.build_request(
            method=request.method,
            url=target_url,
            headers=forward_headers,
            content=body,
        )
        llm_response = await client.send(llm_request, stream=True)
    except httpx.ConnectError as exc:
        await client.aclose()
        return Response(
            content=json.dumps({
                "error": "Proxy cannot reach Ollama.",
                "detail": str(exc),
                "hint": f"Is Ollama running at {settings.ollama_url}?",
            }),
            status_code=502,
            media_type="application/json",
        )

    async def stream_chunks():
        try:
            async for chunk in llm_response.aiter_bytes():
                yield chunk
        finally:
            await llm_response.aclose()
            await client.aclose()

    response_headers = {
        k: v for k, v in llm_response.headers.items()
        if k.lower() not in HOP_BY_HOP
    }

    return StreamingResponse(
        content=stream_chunks(),
        status_code=llm_response.status_code,
        headers=response_headers,
        media_type=llm_response.headers.get("content-type"),
    )
