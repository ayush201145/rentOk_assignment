"""Machine-readable gateway exceptions and sanitized HTTP error handlers."""

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class ErrorDetail(BaseModel):
    """Structured error body returned by all gateway error responses."""

    code: str
    message: str
    request_id: str | None = None


class ErrorResponse(BaseModel):
    """Top-level error envelope."""

    error: ErrorDetail


class GatewayError(Exception):
    """Domain exception mapped to a sanitized HTTP status and machine-readable code."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _get_request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _error_payload(code: str, message: str, request_id: str | None) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "request_id": request_id,
        }
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Register global exception handlers that prevent secret or traceback leaks."""

    @app.exception_handler(GatewayError)
    async def handle_gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
        request_id = _get_request_id(request)
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(exc.code, exc.message, request_id),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = _get_request_id(request)
        errors = exc.errors()
        first_msg = "Request validation failed."
        if errors:
            first = errors[0]
            loc = ".".join(str(part) for part in first.get("loc", []) if part != "body")
            msg = str(first.get("msg", "Invalid value"))
            first_msg = f"{loc}: {msg}" if loc else msg
        return JSONResponse(
            status_code=422,
            content=_error_payload("invalid_request", first_msg, request_id),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        request_id = _get_request_id(request)
        code = "http_error"
        if exc.status_code == 401:
            code = "unauthorized"
        elif exc.status_code == 403:
            code = "forbidden"
        elif exc.status_code == 404:
            code = "not_found"
        elif exc.status_code == 429:
            code = "rate_limited"
        message = exc.detail if isinstance(exc.detail, str) else "Request error."
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(code, message, request_id),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = _get_request_id(request)
        logger.exception("Unhandled error during request_id=%s", request_id)
        return JSONResponse(
            status_code=500,
            content=_error_payload(
                "internal_error",
                "An unexpected internal error occurred.",
                request_id,
            ),
        )
