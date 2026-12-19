"""HTTP API foundation package for Lovshik Hub."""

from hub.api.errors import ErrorCode, HubAPIError, register_exception_handlers
from hub.api.middleware import RequestIDMiddleware, get_request_id

__all__ = [
    "ErrorCode",
    "HubAPIError",
    "RequestIDMiddleware",
    "get_request_id",
    "register_exception_handlers",
]
