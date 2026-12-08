"""Pydantic models of the Amazon orders endpoints (orders read from the confirmation emails)."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field, field_validator

ORDER_STATUSES = ("matched", "unmatched", "ambiguous", "ignored")
EMAIL_KINDS = ("order_confirmation", "shipping", "delivery", "refund", "return", "follow_up", "other")


class AmazonOrderItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    quantity: float = Field(default=1.0, ge=0)
    unit_price: float | None = Field(default=None, ge=0)
    line_total: float | None = Field(default=None, ge=0)
    category: str | None = Field(default=None, max_length=100)
    confidence: float | None = Field(default=None, ge=0, le=1)


class AmazonOrderCreate(BaseModel):
    """What the gateway posts after reading one email. An email that is not an order confirmation is stored too
    (``email_kind`` other than ``order_confirmation``, no order number) so a resent email is not read again."""

    order_number: str | None = Field(default=None, max_length=40)
    order_date: dt.date | None = None
    total: float | None = Field(default=None, ge=0)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    email_kind: str = Field(default="order_confirmation", max_length=24)
    thread_id: str | None = Field(default=None, max_length=128)
    message_id: str | None = Field(default=None, max_length=128)
    subject: str | None = Field(default=None, max_length=300)
    sender: str | None = Field(default=None, max_length=200)
    received_at: dt.datetime | None = None
    summary: str = Field(default="", max_length=5000)
    text: str | None = Field(default=None, max_length=200_000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    items: list[AmazonOrderItemIn] = Field(default_factory=list, max_length=100)
    # look for the movement that paid it and, when found, give it the dominant product's category
    match: bool = True

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        return v.upper()

    @field_validator("email_kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        v = (v or "other").strip().lower()
        return v if v in EMAIL_KINDS else "other"

    @field_validator("order_number")
    @classmethod
    def _order_number(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None

    @field_validator("received_at")
    @classmethod
    def _naive(cls, v: dt.datetime | None) -> dt.datetime | None:
        if v is not None and v.tzinfo is not None:
            v = v.astimezone(dt.UTC).replace(tzinfo=None)
        return v


class AmazonOrderItemUpdate(BaseModel):
    id: int
    category: str | None = Field(default=None, max_length=100)


class AmazonOrderUpdate(BaseModel):
    """The user's corrections: link to a movement (``transaction_id``; null unlinks), ignore the order, fix the
    products' categories."""

    transaction_id: int | None = None
    status: str | None = Field(default=None, pattern=r"^(matched|unmatched|ambiguous|ignored)$")
    category: str | None = Field(default=None, max_length=100)
    items: list[AmazonOrderItemUpdate] | None = Field(default=None, max_length=100)
    # when linking: also set the movement's category from the order (default yes)
    apply_category: bool = True


class RematchRequest(BaseModel):
    order_ids: list[int] | None = Field(default=None, max_length=500)


__all__ = [
    "EMAIL_KINDS",
    "ORDER_STATUSES",
    "AmazonOrderCreate",
    "AmazonOrderItemIn",
    "AmazonOrderItemUpdate",
    "AmazonOrderUpdate",
    "RematchRequest",
]
