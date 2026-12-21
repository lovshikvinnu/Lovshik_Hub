"""Application registry services for Lovshik Hub M1."""

from hub.apps.service import (
    get_active_app,
    list_active_apps,
    register_app,
    unregister_app,
    update_app_metadata,
)

__all__ = [
    "get_active_app",
    "list_active_apps",
    "register_app",
    "unregister_app",
    "update_app_metadata",
]
