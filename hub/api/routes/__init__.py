"""API route packages for Lovshik Hub."""

from hub.api.routes.apps import router as apps_router
from hub.api.routes.audit import router as audit_router
from hub.api.routes.auth import protected_auth_router, public_auth_router
from hub.api.routes.backups import router as backups_router
from hub.api.routes.deployments import router as deployments_router
from hub.api.routes.health import router as health_router
from hub.api.routes.observability import router as observability_router
from hub.api.routes.overrides import router as overrides_router
from hub.api.routes.ports import router as ports_router
from hub.api.routes.routes import router as routes_router
from hub.api.routes.secrets import router as secrets_router

__all__ = [
    "apps_router",
    "audit_router",
    "backups_router",
    "deployments_router",
    "health_router",
    "observability_router",
    "overrides_router",
    "ports_router",
    "protected_auth_router",
    "public_auth_router",
    "routes_router",
    "secrets_router",
]
