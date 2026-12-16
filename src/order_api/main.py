from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from order_api.api.responses import error_response
from order_api.api.v1.router import readiness, router
from order_api.core.config import get_settings
from order_api.core.database import get_db
from order_api.core.error_handlers import (
    app_error_handler,
    http_error_handler,
    integrity_error_handler,
    unexpected_error_handler,
    validation_error_handler,
)
from order_api.core.exceptions import AppError
from order_api.core.logging import configure_logging
from order_api.middleware.request_id import RequestIDMiddleware
from order_api.worker import lifespan

configure_logging()
settings = get_settings()
app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
)
app.add_middleware(RequestIDMiddleware)
app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.add_exception_handler(IntegrityError, integrity_error_handler)
app.add_exception_handler(StarletteHTTPException, http_error_handler)
app.add_exception_handler(Exception, unexpected_error_handler)
app.include_router(router, prefix="/api/v1")


@app.get("/demo", include_in_schema=False)
def demo():
    return FileResponse(Path(__file__).parent / "static" / "demo.html")


@app.get("/health", tags=["health"])
def health():
    return {"status": "ok"}


@app.get(
    "/ready",
    tags=["health"],
    responses={503: error_response("Database unavailable")},
)
def ready(db: Session = Depends(get_db)):
    try:
        readiness(db)
    except Exception as exc:
        raise AppError("SERVICE_UNAVAILABLE", "Database unavailable.", status_code=503) from exc
    return {"status": "ready"}


@app.get("/demo/operations.js", include_in_schema=False)
def demo_script():
    return FileResponse(
        Path(__file__).parent / "static" / "operations.js", media_type="text/javascript"
    )
