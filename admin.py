"""
admin.py — FastAPI router for the admin panel API.

All mutating endpoints (POST, DELETE) require a valid admin JWT.
The login endpoint (POST /admin/login) is the only public admin route.

Endpoints:
  POST   /admin/login          → { token }
  GET    /admin/keys           → [ ApiKey, ... ]
  POST   /admin/keys           → { id, name, key_prefix, raw_key }
  DELETE /admin/keys/{id}      → { ok }
  POST   /admin/keys/{id}/revoke → { ok }
  GET    /admin/stats          → aggregate stats
"""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.auth import check_admin_password, create_admin_token, require_admin
from app.database import (
    create_api_key, delete_api_key, list_api_keys, revoke_api_key
)

router = APIRouter(prefix="/admin", tags=["admin"])


# ---------------------------------------------------------------------------
# Pydantic request / response models
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    password: str


class LoginResponse(BaseModel):
    token: str


class CreateKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100,
                      description="Human-readable label for this key")


class CreateKeyResponse(BaseModel):
    id: int
    name: str
    key_prefix: str
    raw_key: str   # shown ONCE — never stored


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest) -> LoginResponse:
    """
    Exchange the admin password for a short-lived JWT.
    The JWT is stored in the browser's localStorage by the admin SPA.
    """
    if not check_admin_password(body.password):
        # Deliberately vague error — don't confirm whether the user even exists
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect password.",
        )
    return LoginResponse(token=create_admin_token())


@router.get("/keys")
async def get_keys(_: Annotated[None, Depends(require_admin)]):
    """List all API keys. Sensitive — requires admin JWT."""
    keys = await list_api_keys()
    return [asdict(k) for k in keys]


@router.post("/keys", response_model=CreateKeyResponse, status_code=201)
async def add_key(
    body: CreateKeyRequest,
    _: Annotated[None, Depends(require_admin)],
) -> CreateKeyResponse:
    """
    Create a new API key. The raw key is returned once and never retrievable again.
    The admin must copy it immediately.
    """
    raw = await create_api_key(body.name)
    keys = await list_api_keys()
    new = next(k for k in keys if k.name == body.name and k.key_prefix == raw[5:13])
    return CreateKeyResponse(
        id=new.id,
        name=new.name,
        key_prefix=new.key_prefix,
        raw_key=raw,
    )


@router.post("/keys/{key_id}/revoke")
async def revoke_key(
    key_id: int,
    _: Annotated[None, Depends(require_admin)],
):
    """Deactivate a key. It will be rejected on future requests but stays in the DB."""
    ok = await revoke_api_key(key_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Key not found.")
    return {"ok": True}


@router.delete("/keys/{key_id}")
async def remove_key(
    key_id: int,
    _: Annotated[None, Depends(require_admin)],
):
    """Permanently delete a key record."""
    ok = await delete_api_key(key_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Key not found.")
    return {"ok": True}


@router.get("/stats")
async def stats(_: Annotated[None, Depends(require_admin)]):
    """Aggregate usage statistics for the dashboard."""
    keys = await list_api_keys()
    return {
        "total_keys": len(keys),
        "active_keys": sum(1 for k in keys if k.is_active),
        "total_requests": sum(k.request_count for k in keys),
    }
