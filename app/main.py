from http import HTTPStatus
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import admin, shop
from app.domain.errors import HTTP_STATUS, DomainError, ErrorCode

app = FastAPI(title="Uniblox checkout and rewards service")
app.include_router(shop.router)
app.include_router(admin.router)

# The reviewer UI: plain HTML and JavaScript in frontend/, served from the same origin as
# the API, so it needs no CORS setup and no build step. Open http://localhost:8000/ui/.
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
app.mount("/ui", StaticFiles(directory=FRONTEND, html=True), name="ui")


@app.get("/health", tags=["ops"])
def health() -> dict[str, str]:
    return {"status": "ok"}


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """The one error shape: {"error": {"code", "message", "details"}}."""
    content = {"error": {"code": code, "message": message, "details": details or {}}}
    return JSONResponse(jsonable_encoder(content), status_code=status_code, headers=headers)


@app.exception_handler(DomainError)
def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
    return error_response(exc.status_code, exc.code, exc.message, exc.details)


@app.exception_handler(RequestValidationError)
def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"field": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
        for error in exc.errors()
    ]
    code = ErrorCode.VALIDATION_ERROR
    return error_response(HTTP_STATUS[code], code, "The request is not valid.", {"errors": errors})


# Starlette's class, not FastAPI's subclass: unknown routes (404) and wrong methods (405)
# raise the Starlette one, and they should get the same error shape.
@app.exception_handler(StarletteHTTPException)
def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = HTTPStatus(exc.status_code).name
    return error_response(exc.status_code, code, str(exc.detail), headers=exc.headers)


# Anything unexpected (a bug, a lost database connection). The message is fixed so that
# no internal detail leaks; Starlette re-raises the exception afterwards, so the server
# log still has the traceback.
@app.exception_handler(Exception)
def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    return error_response(500, "INTERNAL_ERROR", "Internal server error.")
