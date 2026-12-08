"""Pydantic models of the documents endpoints."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, List, Optional

from pydantic import BaseModel, Field, field_validator

KIND_PATTERN = r"^[a-z0-9][a-z0-9_]{0,63}$"
# base64 of a 10 MB file is ~13.4 MB; the gateway refuses bigger uploads before they get here
MAX_CONTENT_BASE64 = 14 * 1024 * 1024


def normalize_kind(value: str) -> str:
    """``F24``, ``Busta paga`` → ``f24``, ``busta_paga``: one spelling per kind so the groups stay together."""
    slug = re.sub(r"[^a-z0-9]+", "_", (value or "").strip().lower()).strip("_")
    return slug[:64] or "other"


class Fact(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=120)
    value: str = Field(default="", max_length=2000)


class DocumentAnalysisFields(BaseModel):
    """What a reading of the document says. Shared by create (the gateway's analysis) and update (the user)."""

    kind: Optional[str] = Field(default=None, max_length=64)
    title: Optional[str] = Field(default=None, max_length=300)
    summary: Optional[str] = Field(default=None, max_length=20_000)
    issuer: Optional[str] = Field(default=None, max_length=200)
    document_date: Optional[dt.date] = None
    period_start: Optional[dt.date] = None
    period_end: Optional[dt.date] = None
    due_date: Optional[dt.date] = None
    amount: Optional[float] = None
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    facts: Optional[List[Fact]] = Field(default=None, max_length=200)
    tags: Optional[List[str]] = Field(default=None, max_length=50)
    confidence: Optional[float] = Field(default=None, ge=0, le=1)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: Optional[str]) -> Optional[str]:
        return normalize_kind(v) if v is not None else None

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        seen: List[str] = []
        for tag in v:
            clean = " ".join(str(tag).split()).strip().lower()[:60]
            if clean and clean not in seen:
                seen.append(clean)
        return seen

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: Optional[str]) -> Optional[str]:
        return v.upper() if v else v


class DocumentCreate(DocumentAnalysisFields):
    filename: str = Field(min_length=1, max_length=300)
    content_type: str = Field(default="application/octet-stream", max_length=100)
    content_base64: str = Field(min_length=1, max_length=MAX_CONTENT_BASE64)
    text: Optional[str] = Field(default=None, max_length=2_000_000)
    status: str = Field(default="ready", pattern=r"^(ready|failed)$")
    analysis_source: str = Field(default="ai", pattern=r"^(ai|user|none)$")
    # look for the transactions that paid this document (same amount, close date) and link them
    link_transactions: bool = True


class DocumentUpdate(DocumentAnalysisFields):
    linked_transaction_ids: Optional[List[int]] = Field(default=None, max_length=100)
    filename: Optional[str] = Field(default=None, min_length=1, max_length=300)


class LinkRequest(BaseModel):
    transaction_ids: List[int] = Field(min_length=1, max_length=100)


class DocumentOut(BaseModel):
    model_config = {"extra": "allow"}

    id: int
    kind: str
    title: str
    filename: str


__all__ = [
    "DocumentCreate", "DocumentUpdate", "DocumentAnalysisFields", "Fact", "LinkRequest", "DocumentOut",
    "normalize_kind", "KIND_PATTERN",
]
