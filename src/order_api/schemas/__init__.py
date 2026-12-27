import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pydantic.json_schema import SkipJsonSchema

from order_api.core.limits import PG_INT_MAX, PG_INT_MIN
from order_api.models import OrderStatus, UserRole


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Any
    request_id: str | None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class RegisterRequest(BaseModel):
    organization_name: str = Field(min_length=1, max_length=200)
    organization_slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    organization_slug: str
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: UserRole
    is_active: bool = True


class UserPatch(BaseModel):
    email: EmailStr | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: UserRole | None = None
    is_active: bool | None = None


class UserOut(ORMModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    email: str
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CustomerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr | None = None
    country: str | None = Field(default=None, min_length=2, max_length=2)

    @field_validator("country")
    @classmethod
    def normalize_country(cls, value: str | None) -> str | None:
        return value.upper() if value else value


class CustomerPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    email: EmailStr | None = None
    country: str | None = Field(default=None, min_length=2, max_length=2)


class CustomerOut(ORMModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    email: str | None
    country: str | None
    created_at: datetime
    updated_at: datetime


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    unit_price_cents: int = Field(ge=0, le=PG_INT_MAX)
    stock_quantity: int = Field(default=0, ge=0, le=PG_INT_MAX)
    is_active: bool = True


class ProductPatch(BaseModel):
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    unit_price_cents: int | None = Field(default=None, ge=0, le=PG_INT_MAX)
    is_active: bool | None = None


class StockAdjustment(BaseModel):
    quantity_delta: int = Field(ge=PG_INT_MIN, le=PG_INT_MAX)
    reason: str = Field(min_length=1, max_length=200)


class ProductOut(ORMModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    sku: str
    name: str
    unit_price_cents: int
    stock_quantity: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class OrderItemCreate(BaseModel):
    product_id: uuid.UUID
    quantity: int = Field(gt=0, le=PG_INT_MAX)


class OrderItemPatch(BaseModel):
    quantity: int = Field(gt=0, le=PG_INT_MAX)
    version: int = Field(gt=0, le=PG_INT_MAX)


class OrderItemOut(ORMModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    order_id: uuid.UUID
    product_id: uuid.UUID
    quantity: int
    unit_price_cents: int
    line_total_cents: int


class OrderCreate(BaseModel):
    customer_id: uuid.UUID
    currency: str = Field(pattern=r"^[A-Za-z]{3}$")
    items: list[OrderItemCreate] = Field(min_length=1)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class OrderPatch(BaseModel):
    customer_id: uuid.UUID | SkipJsonSchema[None] = Field(default_factory=lambda: None)
    currency: str | SkipJsonSchema[None] = Field(
        default_factory=lambda: None, pattern=r"^[A-Za-z]{3}$"
    )
    version: int = Field(gt=0, le=PG_INT_MAX)

    @field_validator("customer_id", "currency", mode="before")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Omit this field to leave it unchanged.")
        return value

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None


class VersionRequest(BaseModel):
    version: int = Field(gt=0, le=PG_INT_MAX)


class ReservationRequest(VersionRequest):
    ttl_seconds: int = Field(default=900, ge=5, le=1800)


class Availability(BaseModel):
    stock_quantity: int
    reserved: int
    available: int
    as_of: datetime


class OrderOut(ORMModel):
    reservation_status: str | None
    reservation_expires_at: datetime | None
    id: uuid.UUID
    organization_id: uuid.UUID
    customer_id: uuid.UUID
    status: OrderStatus
    currency: str
    total_amount_cents: int
    version: int
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemOut]


class AuditLogOut(ORMModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    actor_id: uuid.UUID | None
    entity_type: str
    entity_id: uuid.UUID
    action: str
    changes: dict
    created_at: datetime


class ExceptionOut(ORMModel):
    id: uuid.UUID
    order_id: uuid.UUID
    order_version: int
    kind: str
    severity: str
    status: str
    details: dict
    assigned_to: uuid.UUID | None
    resolution: str | None
    created_at: datetime
    updated_at: datetime


class CloseException(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


class AttemptOut(ORMModel):
    number: int
    replay_count: int
    status_code: int | None
    error: str | None
    created_at: datetime


class DeliveryOut(ORMModel):
    id: uuid.UUID
    order_id: uuid.UUID
    event_type: str
    status: str
    attempt_count: int
    replay_count: int
    next_attempt_at: datetime | None
    delivered_at: datetime | None
    last_error: str | None
    created_at: datetime
    attempts: list[AttemptOut]


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replay_count: int = Field(ge=0, le=2)
