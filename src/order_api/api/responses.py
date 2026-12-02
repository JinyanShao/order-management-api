"""Shared OpenAPI response declarations for the public error envelope."""

from typing import Any

from order_api.schemas import ErrorResponse


def error_response(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


AUTHENTICATION_REQUIRED = error_response("Authentication required or invalid access token")
PERMISSION_DENIED = error_response("Authenticated user lacks the required role")
RESOURCE_NOT_FOUND = error_response("Resource not found in the current organization")
RESOURCE_CONFLICT = error_response(
    "Resource conflict, invalid state transition, or supported numeric limit reached"
)
VALIDATION_ERROR = error_response("Request validation or numeric boundary check failed")

COMMON_ERROR_RESPONSES = {
    401: AUTHENTICATION_REQUIRED,
    403: PERMISSION_DENIED,
    404: RESOURCE_NOT_FOUND,
    409: RESOURCE_CONFLICT,
    422: VALIDATION_ERROR,
}

AUTH_ERROR_RESPONSES = {
    401: AUTHENTICATION_REQUIRED,
    409: RESOURCE_CONFLICT,
    422: VALIDATION_ERROR,
}

AUDIT_ERROR_RESPONSES = {
    401: AUTHENTICATION_REQUIRED,
    403: PERMISSION_DENIED,
    404: RESOURCE_NOT_FOUND,
    422: VALIDATION_ERROR,
}
