"""Amazon orders read from the confirmation emails, tied to the bank movements that paid them.

The gateway's webhook receives the emails, the model turns each into an order (products, prices, categories) and
posts it here. This service stores it, finds the movement that paid it and gives that movement the category of the
dominant product, the way the Amazon CSV import does: an Amazon charge in the statement says "AMAZON", the email
says it was nappies.

Matching (``match_orders_to_transactions`` of the gateway's CSV parser, kept in step): a candidate mentions Amazon
in its wording, has the order's total in cents (either sign, in practice an expense) and a date within
``MATCH_WINDOW_DAYS`` after the order (Amazon charges at shipment); a movement can pay one order only. One
candidate is a match, several are ``ambiguous`` (the user picks), none is ``unmatched`` and retried after every
import (``rematch_pending``). The category is a suggestion (``category_source: ai``) until the user confirms it in
the review queue; a movement the user already confirmed keeps its category.
"""

from __future__ import annotations

import builtins
import datetime as dt
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, defer, selectinload

from src.clock import utc_now
from src.database.models import AmazonOrder, AmazonOrderItem, Transaction
from src.models.amazon_orders import AmazonOrderCreate, AmazonOrderUpdate

AMAZON_MARKERS = ("amazon", "amzn")
MATCH_WINDOW_DAYS = 30
MAX_LIST = 500
TEXT_SEARCH_MAX = 200


class AmazonOrderError(ValueError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def dominant_category(items: Iterable[Any]) -> str | None:
    """The category of the product that weighs most in the order (line total, else unit price × quantity), the
    first categorised one when no prices are known."""
    best: str | None = None
    best_weight = -1.0
    for item in items:
        category = getattr(item, "category", None) if not isinstance(item, dict) else item.get("category")
        if not category:
            continue
        if isinstance(item, dict):
            line_total, unit_price, quantity = item.get("line_total"), item.get("unit_price"), item.get("quantity") or 1
        else:
            line_total, unit_price, quantity = item.line_total, item.unit_price, item.quantity or 1
        weight = line_total if line_total is not None else (unit_price or 0) * quantity
        if weight > best_weight:
            best, best_weight = category, weight
    return best


class AmazonOrderService:
    def __init__(self, session: Session):
        self.session = session
        self.workspace_id: int = session.info["workspace_id"]

    # ------------------------------------------------------------------ reading

    def _query(self):
        return self.session.query(AmazonOrder).options(defer(AmazonOrder.email_text), selectinload(AmazonOrder.items))

    def _get(self, order_id: int) -> AmazonOrder:
        row = self._query().filter(AmazonOrder.id == order_id).one_or_none()
        if row is None:
            raise LookupError(f"Amazon order {order_id} not found")
        return row

    def get(self, order_id: int, include_text: bool = False) -> dict[str, Any]:
        row = self._get(order_id)
        if include_text:
            row = self.session.query(AmazonOrder).options(selectinload(AmazonOrder.items)).filter(AmazonOrder.id == order_id).one()
        out = row.to_dict(include_text=include_text)
        out["transaction"] = self._transaction_dict(row.transaction_id)
        out["candidates"] = self._transactions(row.candidate_transaction_ids or []) if row.status == "ambiguous" else []
        return out

    def list(
        self,
        status: str | None = None,
        year: int | None = None,
        query: str | None = None,
        ids: builtins.list[int] | None = None,
        transaction_id: int | None = None,
        include_ignored: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> builtins.list[dict[str, Any]]:
        """Newest first by order date (receipt date when unknown). ``query`` matches products, order number,
        subject or summary, case-insensitively."""
        q = self._query()
        if status:
            q = q.filter(AmazonOrder.status == status)
        elif not include_ignored:
            q = q.filter(AmazonOrder.status != "ignored")
        if year:
            start, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
            q = q.filter(or_(
                AmazonOrder.order_date.between(start, end),
                AmazonOrder.order_date.is_(None) & AmazonOrder.created_at.between(
                    dt.datetime(year, 1, 1), dt.datetime(year, 12, 31, 23, 59, 59)
                ),
            ))
        if ids:
            q = q.filter(AmazonOrder.id.in_(ids[:MAX_LIST]))
        if transaction_id is not None:
            q = q.filter(AmazonOrder.transaction_id == transaction_id)
        if query and query.strip():
            needle = f"%{query.strip().lower()[:TEXT_SEARCH_MAX]}%"
            with_product = self.session.query(AmazonOrderItem.order_id).filter(func.lower(AmazonOrderItem.name).like(needle))
            q = q.filter(or_(
                func.lower(AmazonOrder.order_number).like(needle),
                func.lower(AmazonOrder.subject).like(needle),
                func.lower(AmazonOrder.summary).like(needle),
                AmazonOrder.id.in_(with_product),
            ))
        rows = (
            q.order_by(func.coalesce(AmazonOrder.order_date, func.date(AmazonOrder.created_at)).desc(), AmazonOrder.id.desc())
            .offset(max(offset, 0))
            .limit(max(1, min(limit, MAX_LIST)))
            .all()
        )
        return [row.to_dict() for row in rows]

    def summary(self) -> dict[str, Any]:
        """Counts per status and the matched total: the tiles of the Amazon page."""
        rows = (
            self.session.query(AmazonOrder.status, func.count(AmazonOrder.id), func.sum(AmazonOrder.total))
            .group_by(AmazonOrder.status)
            .all()
        )
        counts = {status: 0 for status in ("matched", "unmatched", "ambiguous", "ignored")}
        amounts = dict(counts)
        for status, count, total in rows:
            counts[status] = int(count)
            amounts[status] = round(float(total or 0), 2)
        orders = counts["matched"] + counts["unmatched"] + counts["ambiguous"]
        return {
            "orders": orders,
            "matched": counts["matched"],
            "unmatched": counts["unmatched"],
            "ambiguous": counts["ambiguous"],
            "ignored": counts["ignored"],
            "amount_matched": amounts["matched"],
            "amount_pending": round(amounts["unmatched"] + amounts["ambiguous"], 2),
        }

    def seen_message_ids(self, message_ids: builtins.list[str]) -> builtins.list[str]:
        """The ids among ``message_ids`` already stored: the webhook skips them (an email resent by the script)."""
        if not message_ids:
            return []
        rows = self.session.query(AmazonOrder.message_id).filter(AmazonOrder.message_id.in_(message_ids[:500])).all()
        return sorted({m for (m,) in rows if m})

    def known_order_numbers(self, order_numbers: builtins.list[str]) -> builtins.list[str]:
        """The numbers among ``order_numbers`` already stored as order confirmations: a later email about one of
        them (shipping, delivery) is a follow-up the webhook keeps without reading it."""
        if not order_numbers:
            return []
        rows = (
            self.session.query(AmazonOrder.order_number)
            .filter(AmazonOrder.order_number.in_(order_numbers[:500]), AmazonOrder.email_kind == "order_confirmation")
            .all()
        )
        return sorted({n for (n,) in rows if n})

    # ------------------------------------------------------------------ writing

    def create(self, data: AmazonOrderCreate) -> dict[str, Any]:
        """Store the order read from an email. The same ``order_number`` again updates the stored order (a later
        email of the same thread, a re-read) and keeps its link; the same ``message_id`` again is returned as is
        with ``duplicate: true``."""
        if data.message_id:
            existing = self._query().filter(AmazonOrder.message_id == data.message_id).first()
            if existing is not None:
                out = self.get(existing.id)
                out["duplicate"] = True
                return out
        is_order = data.email_kind == "order_confirmation" and bool(data.order_number)
        row: AmazonOrder | None = None
        if is_order:  # a shipping or refund notice of a known order never overwrites the order: it is its own row
            row = self._query().filter(AmazonOrder.order_number == data.order_number).first()
        created = row is None
        if row is None:
            row = AmazonOrder(status="unmatched")
            self.session.add(row)
        row.order_number = data.order_number if is_order else None
        row.order_date = data.order_date or row.order_date
        row.total = round(data.total, 2) if data.total is not None else row.total
        row.currency = data.currency or row.currency or "EUR"
        row.email_kind = data.email_kind
        row.thread_id = data.thread_id or row.thread_id
        row.message_id = data.message_id or row.message_id
        row.subject = data.subject or row.subject
        row.sender = data.sender or row.sender
        row.received_at = data.received_at or row.received_at
        row.summary = data.summary or row.summary or ""
        row.email_text = data.text if data.text is not None else row.email_text
        row.confidence = data.confidence if data.confidence is not None else row.confidence
        if not is_order:
            row.status = "ignored"
        if data.items and (created or not any(i.category_source == "user" for i in row.items)):
            row.items = [
                AmazonOrderItem(
                    position=pos, name=item.name[:300], quantity=item.quantity or 1.0, unit_price=item.unit_price,
                    line_total=item.line_total, category=item.category, confidence=item.confidence, category_source="ai",
                )
                for pos, item in enumerate(data.items)
            ]
            row.category = dominant_category(row.items)
        row.updated_at = utc_now()
        self.session.flush()
        if is_order and data.match and row.transaction_id is None and row.status != "ignored":
            self._match(row, apply_category=True)
        self.session.commit()
        out = self.get(row.id)
        out["duplicate"] = False
        out["created"] = created
        return out

    def update(self, order_id: int, data: AmazonOrderUpdate) -> dict[str, Any]:
        row = self._get(order_id)
        changed = data.model_dump(exclude_unset=True)
        if "items" in changed and data.items:
            by_id = {item.id: item for item in row.items}
            for fix in data.items:
                if fix.id in by_id:
                    by_id[fix.id].category = fix.category
                    by_id[fix.id].category_source = "user"
                    by_id[fix.id].confidence = 1.0
            row.category = dominant_category(row.items)
        if "category" in changed:
            row.category = data.category
        if "transaction_id" in changed:
            if data.transaction_id is None:
                self._unlink(row)
            else:
                self._link(row, data.transaction_id, source="user", apply_category=data.apply_category)
        if "status" in changed and data.status:
            if data.status == "ignored":
                self._unlink(row)
                row.status = "ignored"
            elif data.status == "unmatched" and row.transaction_id is None:
                row.status = "unmatched"
                row.candidate_transaction_ids = []
        row.updated_at = utc_now()
        self.session.commit()
        return self.get(order_id)

    def delete(self, order_id: int) -> None:
        row = self._get(order_id)
        self.session.delete(row)
        self.session.commit()

    def rematch(self, order_ids: builtins.list[int] | None = None) -> dict[str, Any]:
        """Try again to find the movements of the orders still pending (or of ``order_ids``): after an import, a
        bank sync, or from the button on the Amazon page."""
        q = self._query().filter(AmazonOrder.transaction_id.is_(None), AmazonOrder.status.in_(("unmatched", "ambiguous")))
        if order_ids:
            q = q.filter(AmazonOrder.id.in_(order_ids[:MAX_LIST]))
        rows = q.order_by(AmazonOrder.order_date, AmazonOrder.id).all()
        for row in rows:
            if row.transaction_id is None:  # a row paired by an earlier one in this loop is done
                self._match(row, apply_category=True)
        matched = [row.id for row in rows if row.transaction_id is not None]
        self.session.commit()
        return {"checked": len(rows), "matched": len(matched), "matched_ids": matched}

    def rematch_pending(self) -> int:
        """Called after an import: cheap when nothing is pending."""
        pending = self.session.query(func.count(AmazonOrder.id)).filter(
            AmazonOrder.transaction_id.is_(None), AmazonOrder.status.in_(("unmatched", "ambiguous"))
        ).scalar()
        if not pending:
            return 0
        return self.rematch()["matched"]

    # ------------------------------------------------------------------ matching

    def _used_transaction_ids(self) -> set:
        rows = self.session.query(AmazonOrder.transaction_id).filter(AmazonOrder.transaction_id.isnot(None)).all()
        return {t for (t,) in rows}

    def candidates(self, row: AmazonOrder) -> builtins.list[Transaction]:
        """Movements that look like the payment of ``row``: Amazon in the wording, the order's total in cents,
        dated from the order day to ``MATCH_WINDOW_DAYS`` after, not already paying another order."""
        if row.total is None or row.total < 0.005 or row.order_date is None:
            return []
        cents = round(abs(row.total) * 100)
        lo, hi = row.order_date, row.order_date + dt.timedelta(days=MATCH_WINDOW_DAYS)
        q = (
            self.session.query(Transaction)
            .filter(func.round(func.abs(Transaction.amount) * 100) == cents)
            .filter(Transaction.date.between(lo, hi))
            .filter(Transaction.is_transfer.is_(False))
            .filter(or_(*[func.lower(Transaction.description).like(f"%{m}%") for m in AMAZON_MARKERS]))
        )
        used = self._used_transaction_ids() - ({row.transaction_id} if row.transaction_id else set())
        return [t for t in q.order_by(Transaction.date, Transaction.id).all() if t.id not in used]

    def _match(self, row: AmazonOrder, apply_category: bool) -> bool:
        found = self.candidates(row)
        if len(found) == 1:
            self._link(row, found[0].id, source="auto", apply_category=apply_category, transaction=found[0])
            return True
        if len(found) > 1 and self._pair_equal_totals(row, found, apply_category):
            return True
        row.candidate_transaction_ids = [t.id for t in found]
        row.status = "ambiguous" if found else "unmatched"
        return False

    def _pair_equal_totals(self, row: AmazonOrder, found: builtins.list[Transaction], apply_category: bool) -> bool:
        """Several Amazon charges of the order's total. When the pending orders of that total are exactly as many
        as the charges they could be paid by, every pairing gives the same figures (two identical action cams on
        the same day), so the orders are paired by date instead of waiting for the user (asked 2026-12-08).
        With more charges than orders, or an order whose window holds none of the leftover charges, nothing is
        decided and the orders stay ambiguous."""
        cents = round(abs(row.total) * 100)
        peers = [
            o for o in self._query()
            .filter(AmazonOrder.id != row.id, AmazonOrder.transaction_id.is_(None), AmazonOrder.status.in_(("unmatched", "ambiguous")))
            .all()
            if o.total is not None and o.order_date is not None and round(abs(o.total) * 100) == cents
        ]
        if not peers:
            return False
        group = sorted([row, *peers], key=lambda o: (o.order_date, o.id))
        options = {o.id: (found if o.id == row.id else self.candidates(o)) for o in group}
        pool = {t.id for ts in options.values() for t in ts}
        if len(pool) != len(group):
            return False
        taken: set = set()
        plan = []
        for order in group:  # oldest order takes the earliest charge it can be paid by
            pick = next((t for t in options[order.id] if t.id not in taken), None)
            if pick is None:
                return False
            taken.add(pick.id)
            plan.append((order, pick))
        for order, charge in plan:
            self._link(order, charge.id, source="auto", apply_category=apply_category, transaction=charge)
        return True

    def _link(
        self, row: AmazonOrder, transaction_id: int, source: str, apply_category: bool, transaction: Transaction | None = None
    ) -> None:
        tx = transaction or self.session.get(Transaction, transaction_id)
        if tx is None:
            raise AmazonOrderError(404, f"Transaction {transaction_id} not found")
        other = (
            self.session.query(AmazonOrder)
            .filter(AmazonOrder.transaction_id == transaction_id, AmazonOrder.id != row.id)
            .first()
        )
        if other is not None:
            raise AmazonOrderError(409, f"Transaction {transaction_id} already pays order {other.order_number or other.id}")
        row.transaction_id = tx.id
        row.status = "matched"
        row.match_source = source
        row.candidate_transaction_ids = []
        if apply_category and row.category:
            self._suggest_category(tx, row)

    def _unlink(self, row: AmazonOrder) -> None:
        row.transaction_id = None
        row.match_source = None
        row.candidate_transaction_ids = []
        row.status = "unmatched"

    def _suggest_category(self, tx: Transaction, row: AmazonOrder) -> None:
        """The dominant product's category on the movement, as a suggestion: a category the user (or a rule)
        confirmed is never overwritten."""
        if tx.reviewed or not row.category or tx.category == row.category:
            return
        confidences = [i.confidence for i in row.items if i.category == row.category and i.confidence is not None]
        tx.category = row.category
        tx.category_source = "ai"
        tx.confidence = round(max(confidences), 2) if confidences else None
        tx.reviewed = False
        tx.updated_at = utc_now()

    # ------------------------------------------------------------------ helpers

    def _transactions(self, ids: builtins.list[int]) -> builtins.list[dict[str, Any]]:
        if not ids:
            return []
        rows = self.session.query(Transaction).filter(Transaction.id.in_(ids)).order_by(Transaction.date, Transaction.id).all()
        return [t.to_dict() for t in rows]

    def _transaction_dict(self, transaction_id: int | None) -> dict[str, Any] | None:
        if transaction_id is None:
            return None
        tx = self.session.get(Transaction, transaction_id)
        return tx.to_dict() if tx is not None else None


__all__ = ["AMAZON_MARKERS", "MATCH_WINDOW_DAYS", "AmazonOrderError", "AmazonOrderService", "dominant_category"]
