"""Public unversioned health check endpoint."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check() -> dict[str, str]:
    """Return minimal non-sensitive service liveness status."""
    return {"status": "ok"}
