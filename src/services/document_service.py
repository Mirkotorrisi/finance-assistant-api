"""Documents: files the user gives the assistant for context, with the model's reading of them.

A document is *not* a transaction: an F24 that was paid is still one line in a statement; the document explains
it. ``link_transactions`` ties the two by amount and date (the suspect-duplicate rule: same amount, ±3 days) so the
assistant can say "this F24 is the 1.240 € you paid on the 16th". Kinds are free labels: the groups the
Documents page shows are whatever the data contains (``kinds``), the way unknown categories surface in usage.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, defer

from src.clock import utc_now
from src.database.models import Document, Transaction
from src.models.documents import DocumentCreate, DocumentUpdate, normalize_kind

LINK_DAY_WINDOW = 3
MAX_LIST = 500
TEXT_SEARCH_MAX = 200


class DocumentError(ValueError):
    pass


class DocumentService:
    def __init__(self, session: Session):
        self.session = session
        self.workspace_id: int = session.info["workspace_id"]

    # ------------------------------------------------------------------ reading

    def _query(self):
        # the file bytes are loaded only by ``file`` and ``create``: a listing must not pull every PDF into memory
        return self.session.query(Document).options(defer(Document.content))

    def _get(self, document_id: int) -> Document:
        row = self._query().filter(Document.id == document_id).one_or_none()
        if row is None:
            raise LookupError(f"Document {document_id} not found")
        return row

    def get(self, document_id: int, include_text: bool = False) -> Dict[str, Any]:
        return self._get(document_id).to_dict(include_text=include_text)

    def file(self, document_id: int) -> Document:
        row = self.session.query(Document).filter(Document.id == document_id).one_or_none()
        if row is None:
            raise LookupError(f"Document {document_id} not found")
        return row

    def list(
        self,
        kind: Optional[str] = None,
        year: Optional[int] = None,
        tag: Optional[str] = None,
        query: Optional[str] = None,
        ids: Optional[List[int]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Newest first by document date (upload date when unknown). ``query`` matches title, summary, issuer,
        filename or the extracted text, case-insensitively."""
        q = self._query()
        if kind:
            q = q.filter(Document.kind == normalize_kind(kind))
        if year:
            start, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
            q = q.filter(or_(
                Document.document_date.between(start, end),
                Document.document_date.is_(None) & Document.created_at.between(
                    dt.datetime(year, 1, 1), dt.datetime(year, 12, 31, 23, 59, 59)
                ),
            ))
        if ids:
            q = q.filter(Document.id.in_(ids[:MAX_LIST]))
        if query and query.strip():
            needle = f"%{query.strip().lower()[:TEXT_SEARCH_MAX]}%"
            q = q.filter(or_(
                func.lower(Document.title).like(needle),
                func.lower(Document.summary).like(needle),
                func.lower(Document.issuer).like(needle),
                func.lower(Document.filename).like(needle),
                func.lower(Document.text).like(needle),
            ))
        rows = (
            q.order_by(func.coalesce(Document.document_date, func.date(Document.created_at)).desc(), Document.id.desc())
            .offset(max(offset, 0))
            .limit(max(1, min(limit, MAX_LIST)))
            .all()
        )
        out = []
        for row in rows:
            item = row.to_dict()
            if tag and tag.strip().lower() not in [t.lower() for t in item["tags"]]:
                continue
            out.append(item)
        return out

    def kinds(self) -> List[Dict[str, Any]]:
        """The kinds present in the data with how many documents each holds and the latest date: the dynamic
        sections of the Documents page."""
        rows = (
            self.session.query(
                Document.kind,
                func.count(Document.id),
                func.max(func.coalesce(Document.document_date, func.date(Document.created_at))),
                func.sum(Document.amount),
            )
            .group_by(Document.kind)
            .order_by(func.count(Document.id).desc(), Document.kind)
            .all()
        )
        return [
            {"kind": kind, "count": int(count), "latest": str(latest) if latest else None,
             "amount": round(float(total), 2) if total is not None else None}
            for kind, count, latest, total in rows
        ]

    # ------------------------------------------------------------------ writing

    def create(self, data: DocumentCreate, user_id: Optional[str] = None) -> Dict[str, Any]:
        """Store the file and its reading. The same file twice (sha256) in a project returns the stored document
        with ``duplicate: true`` instead of a copy."""
        try:
            content = base64.b64decode(data.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise DocumentError("content_base64 is not valid base64") from exc
        if not content:
            raise DocumentError("The file is empty")
        digest = hashlib.sha256(content).hexdigest()
        existing = self._query().filter(Document.sha256 == digest).first()
        if existing is not None:
            out = existing.to_dict()
            out["duplicate"] = True
            return out
        row = Document(
            user_id=user_id,
            filename=data.filename,
            content_type=data.content_type or "application/octet-stream",
            size=len(content),
            sha256=digest,
            content=content,
            kind=normalize_kind(data.kind or "other"),
            title=(data.title or data.filename)[:300],
            summary=data.summary or "",
            issuer=data.issuer,
            document_date=data.document_date,
            period_start=data.period_start,
            period_end=data.period_end,
            due_date=data.due_date,
            amount=round(data.amount, 2) if data.amount is not None else None,
            currency=data.currency,
            facts=[f.model_dump() for f in (data.facts or [])],
            tags=list(data.tags or []),
            text=data.text,
            status=data.status,
            analysis_source=data.analysis_source,
            confidence=data.confidence,
            linked_transaction_ids=[],
        )
        self.session.add(row)
        self.session.flush()
        if data.link_transactions:
            row.linked_transaction_ids = [t.id for t in self.candidate_transactions(row)]
        self.session.commit()
        out = self._get(row.id).to_dict()
        out["duplicate"] = False
        return out

    def update(self, document_id: int, data: DocumentUpdate) -> Dict[str, Any]:
        """The user's corrections (kind, title, tags, facts, dates, amount, links). They count as confirmed:
        ``analysis_source`` becomes ``user``."""
        row = self._get(document_id)
        changed = data.model_dump(exclude_unset=True)
        if not changed:
            return row.to_dict()
        for field, value in changed.items():
            if field == "kind" and value is not None:
                row.kind = normalize_kind(value)
            elif field == "facts" and value is not None:
                row.facts = [dict(f) for f in value]
            elif field == "amount" and value is not None:
                row.amount = round(float(value), 2)
            elif field == "linked_transaction_ids" and value is not None:
                row.linked_transaction_ids = self._existing_ids(value)
            elif field == "confidence":
                row.confidence = value
            elif value is not None or field in ("issuer", "document_date", "period_start", "period_end", "due_date", "amount", "currency"):
                setattr(row, field, value)
        row.analysis_source = "user"
        row.updated_at = utc_now()
        self.session.commit()
        return self._get(document_id).to_dict()

    def delete(self, document_id: int) -> None:
        row = self._get(document_id)
        self.session.delete(row)
        self.session.commit()

    def link(self, document_id: int, transaction_ids: List[int], unlink: bool = False) -> Dict[str, Any]:
        row = self._get(document_id)
        current = list(row.linked_transaction_ids or [])
        wanted = self._existing_ids(transaction_ids)
        if unlink:
            current = [i for i in current if i not in wanted]
        else:
            current.extend(i for i in wanted if i not in current)
        row.linked_transaction_ids = current
        row.updated_at = utc_now()
        self.session.commit()
        return self._get(document_id).to_dict()

    def linked_transactions(self, document_id: int) -> List[Dict[str, Any]]:
        row = self._get(document_id)
        ids = list(row.linked_transaction_ids or [])
        if not ids:
            return []
        rows = self.session.query(Transaction).filter(Transaction.id.in_(ids)).order_by(Transaction.date.desc()).all()
        return [t.to_dict() for t in rows]

    # ------------------------------------------------------------------ helpers

    def _existing_ids(self, ids: List[int]) -> List[int]:
        if not ids:
            return []
        found = self.session.query(Transaction.id).filter(Transaction.id.in_(ids)).all()
        keep = {i for (i,) in found}
        return [i for i in ids if i in keep]

    def candidate_transactions(self, row: Document) -> List[Transaction]:
        """Transactions that look like the payment of ``row``: same amount in cents (either sign), within
        ``LINK_DAY_WINDOW`` days of the document's date, due date or period end; otherwise within the period."""
        if row.amount is None or abs(row.amount) < 0.005:
            return []
        cents = round(abs(row.amount) * 100)
        anchors = [d for d in (row.document_date, row.due_date, row.period_end) if d is not None]
        q = self.session.query(Transaction).filter(func.round(func.abs(Transaction.amount) * 100) == cents)
        if anchors:
            lo = min(anchors) - dt.timedelta(days=LINK_DAY_WINDOW)
            hi = max(anchors) + dt.timedelta(days=LINK_DAY_WINDOW)
            q = q.filter(Transaction.date.between(lo, hi))
        elif row.period_start and row.period_end:
            q = q.filter(Transaction.date.between(row.period_start, row.period_end))
        else:
            return []
        return q.order_by(Transaction.date.desc()).limit(5).all()
