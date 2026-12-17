"""Standard error envelope and FastAPI exception handlers."""

import logging
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from trading_shared.context import get_request_id

logger = logging.getLogger(__name__)

HTTP_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    429: "TOO_MANY_REQUESTS",
}


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    success: Literal[False] = False
    error: ErrorBody
    request_id: str | None = None


class AppError(Exception):
    """Expected, client-facing error rendered as the error envelope."""

    def __init__(self, code: str, message: str, status_code: int = 400, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def render_error(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
    request_id: str | None = None,
) -> JSONResponse:
    """Render an ``ErrorResponse`` JSON payload populated with ``request_id``."""
    resolved_request_id = request_id if request_id is not None else get_request_id()
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, details=details),
        request_id=resolved_request_id,
    )
    return JSONResponse(status_code=status_code, content=jsonable_encoder(body))


def _render(status_code: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return render_error(status_code, code, message, details)


def _safe_validation_details(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Drop "input" (may echo secrets such as passwords) and "ctx" (may hold exception objects).
    return [
        {key: value for key, value in error.items() if key not in ("input", "ctx", "url")}
        for error in errors
    ]


def register_error_handlers(app: FastAPI) -> None:
    """Render every error — expected or not — with the error envelope."""

    def _req_id(request: Request) -> str | None:
        return get_request_id() or getattr(request.state, "request_id", None)

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        return render_error(
            exc.status_code, exc.code, exc.message, exc.details, request_id=_req_id(request)
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = _safe_validation_details(exc.errors())
        return render_error(
            422,
            "VALIDATION_ERROR",
            "Request validation failed",
            details,
            request_id=_req_id(request),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = HTTP_STATUS_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
        return render_error(exc.status_code, code, str(exc.detail), request_id=_req_id(request))

    @app.exception_handler(Exception)
    async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = _req_id(request)
        uid = getattr(request.state, "user_id", None)
        logger.exception(
            "Unhandled error on %s %s",
            request.method,
            request.url.path,
            extra={
                "request_id": req_id,
                "user_id": uid,
                "method": request.method,
                "path": request.url.path,
                "status_code": 500,
            },
        )
        response = render_error(500, "INTERNAL_ERROR", "Unexpected server error", request_id=req_id)
        if req_id:
            response.headers["X-Request-ID"] = req_id
        return response
