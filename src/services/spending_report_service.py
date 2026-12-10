"""Spending / income totals by category, blueprint group, account or month.

Everything here is a plain sum over the workspace's transactions: transfers between own accounts and
investments (see InvestmentService) are left out, and category names are mapped to the blueprint's keys so groups add up.
"""

import calendar
import datetime
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import extract, func
from sqlalchemy.orm import Session

from src.blueprint import Blueprint, Budget
from src.database.models import Account, Transaction, Workspace
from src.services.coverage import coverage_totals
from src.services.investments import investment_texts, not_investment

GROUP_BYS = ("category", "group", "account", "month")
BUDGET_WARNING_RATIO = 0.8  # spent/amount from which an expense budget is "warning" (before it is "over")
PACE_TOLERANCE = 0.1  # spent/amount within ±10% of the elapsed share of the period is "on_track"


def budget_period(period: str, month_start: datetime.date) -> Tuple[datetime.date, datetime.date]:
    """The calendar bounds a budget is measured over for the month given: that month, or its calendar year."""
    if period == "yearly":
        return datetime.date(month_start.year, 1, 1), datetime.date(month_start.year, 12, 31)
    last = calendar.monthrange(month_start.year, month_start.month)[1]
    return month_start, datetime.date(month_start.year, month_start.month, last)


def elapsed_share(start: datetime.date, end: datetime.date, today: datetime.date) -> float:
    """How much of [start, end] has passed as of ``today`` (whole days, today included): 0.0 before, 1.0 after."""
    if today >= end:
        return 1.0
    if today < start:
        return 0.0
    return round(((today - start).days + 1) / ((end - start).days + 1), 4)


def budget_status(flow: str, spent: float, amount: float, elapsed: float) -> Tuple[str, str]:
    """``(status, pace)``: for an expense ``ok`` | ``warning`` (>= 80 %) | ``over``; for an income target ``behind``
    | ``on_track`` | ``reached``. ``pace`` compares the share spent with the share of the period gone by:
    ``ahead`` | ``on_track`` | ``behind`` (for income, ahead means more than expected so far: good)."""
    ratio = spent / amount if amount else 0.0
    if ratio > elapsed + PACE_TOLERANCE:
        pace = "ahead"
    elif ratio < elapsed - PACE_TOLERANCE:
        pace = "behind"
    else:
        pace = "on_track"
    if flow == "income":
        status = "reached" if round(spent, 2) >= round(amount, 2) else ("on_track" if pace != "behind" else "behind")
    elif round(spent, 2) > round(amount, 2):
        status = "over"
    elif ratio >= BUDGET_WARNING_RATIO:
        status = "warning"
    else:
        status = "ok"
    return status, pace


class SpendingReportService:
    def __init__(self, session: Session):
        self.session = session
        self.workspace_id: int = session.info["workspace_id"]

    def _blueprint(self) -> Blueprint:
        workspace = self.session.get(Workspace, self.workspace_id)
        return Blueprint.model_validate(workspace.blueprint)

    def report(
        self,
        start_date: str,
        end_date: str,
        group_by: str = "category",
        flow: str = "expense",
        account_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        if group_by not in GROUP_BYS:
            raise ValueError(f"group_by must be one of {', '.join(GROUP_BYS)}")
        if flow not in ("expense", "income"):
            raise ValueError("flow must be 'expense' or 'income'")
        try:
            start = datetime.date.fromisoformat(start_date)
            end = datetime.date.fromisoformat(end_date)
        except ValueError:
            raise ValueError("Invalid date format. Use 'YYYY-MM-DD'")

        # the database groups by category, account, month and review state: the rows that come back are a few
        # dozen whatever the number of transactions, and the blueprint mapping below is done once per group
        year, month = extract("year", Transaction.date), extract("month", Transaction.date)
        query = (
            self.session.query(
                Transaction.category,
                Transaction.account_id,
                year,
                month,
                Transaction.reviewed,
                func.count(Transaction.id),
                func.sum(func.abs(Transaction.amount)),
            )
            .filter(
                Transaction.date >= start,
                Transaction.date <= end,
                Transaction.is_transfer.is_(False),
                not_investment(investment_texts(self.session)),  # securities are not spending or income
                Transaction.amount < 0 if flow == "expense" else Transaction.amount > 0,
            )
            .group_by(Transaction.category, Transaction.account_id, year, month, Transaction.reviewed)
        )
        if account_id is not None:
            query = query.filter(Transaction.account_id == account_id)
        rows = query.all()

        blueprint = self._blueprint()
        nodes = blueprint.nodes()
        accounts = {a.id: a.name for a in self.session.query(Account).all()}

        totals: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"amount": 0.0, "count": 0})
        grand_total = 0.0
        transaction_count = 0
        reviewed_amount = unreviewed_amount = 0.0
        reviewed_count = unreviewed_count = 0
        for category, row_account_id, row_year, row_month, reviewed, count, amount in rows:
            amount = float(amount or 0.0)
            grand_total += amount
            transaction_count += count
            if reviewed:
                reviewed_amount, reviewed_count = reviewed_amount + amount, reviewed_count + count
            else:
                unreviewed_amount, unreviewed_count = unreviewed_amount + amount, unreviewed_count + count
            key = blueprint.resolve_category(category)
            if group_by == "category":
                bucket = key or f"?{category}"
                label = nodes[key].label if key else category
                entries = [(bucket, label, {"category_key": key, "mapped": key is not None})]
            elif group_by == "group":
                group_keys = blueprint.groups_of(key) if key else []
                labels = {g.key: g.label for g in blueprint.groups}
                entries = [(g, labels[g], {}) for g in group_keys] or [("_ungrouped", "Senza gruppo", {})]
            elif group_by == "account":
                entries = [(str(row_account_id), accounts.get(row_account_id, "Senza conto"), {"account_id": row_account_id})]
            else:
                month_key = f"{int(row_year):04d}-{int(row_month):02d}"
                entries = [(month_key, month_key, {})]
            for bucket, label, extra in entries:
                slot = totals[bucket]
                slot["amount"] += amount
                slot["count"] += count
                slot.update({"key": bucket, "label": label, **extra})

        items: List[Dict[str, Any]] = sorted(totals.values(), key=lambda i: (-i["amount"], i["label"]))
        for item in items:
            item["amount"] = round(item["amount"], 2)
            item["share"] = round(item["amount"] / grand_total, 4) if grand_total else 0.0
        return {
            "workspace_id": self.workspace_id,
            "start_date": start_date,
            "end_date": end_date,
            "group_by": group_by,
            "flow": flow,
            "total": round(grand_total, 2),
            "transaction_count": transaction_count,
            # how much of this total rests on categories the user confirmed (the rest are suggestions)
            "coverage": coverage_totals(reviewed_amount, unreviewed_amount, reviewed_count, unreviewed_count),
            "items": items,
            # groups can overlap, so their amounts may add up to more than the total
            "note": "A category in several groups counts in each of them." if group_by == "group" else None,
        }


    # ------------------------------------------------------------------ budgets

    def _flow_rows(self, start: datetime.date, end: datetime.date, flow: str) -> List[Tuple[str, bool, int, float]]:
        """``(category text, reviewed, count, amount)`` per stored category in the period: the database sums."""
        rows = (
            self.session.query(
                Transaction.category, Transaction.reviewed, func.count(Transaction.id), func.sum(func.abs(Transaction.amount))
            )
            .filter(
                Transaction.date >= start,
                Transaction.date <= end,
                Transaction.is_transfer.is_(False),
                not_investment(investment_texts(self.session)),
                Transaction.amount < 0 if flow == "expense" else Transaction.amount > 0,
            )
            .group_by(Transaction.category, Transaction.reviewed)
            .all()
        )
        return [(category, bool(reviewed), int(count), float(amount or 0.0)) for category, reviewed, count, amount in rows]

    def budgets(self, month: Optional[str] = None, today: Optional[datetime.date] = None) -> Dict[str, Any]:
        """Every budget of the blueprint against the transactions of ``month`` (``YYYY-MM``, default: the current
        one): a monthly budget is measured over that month, a yearly one over its calendar year. Each item carries
        the amount spent (or earned), what is left, the share of the period gone by and a status; coverage says how
        much of the spent amount rests on confirmed categories."""
        today = today or datetime.date.today()
        month = month or today.strftime("%Y-%m")
        try:
            month_start = datetime.date.fromisoformat(f"{month}-01")
        except ValueError:
            raise ValueError("month must be YYYY-MM")
        blueprint = self._blueprint()
        rows_cache: Dict[Tuple[datetime.date, datetime.date, str], List[Tuple[str, bool, int, float]]] = {}
        resolved: Dict[str, Optional[str]] = {}
        items: List[Dict[str, Any]] = []
        for budget in blueprint.budgets:
            start, end = budget_period(budget.period, month_start)
            cache_key = (start, end, budget.flow)
            if cache_key not in rows_cache:
                rows_cache[cache_key] = self._flow_rows(start, end, budget.flow)
            keys: Optional[Set[str]] = blueprint.budget_categories(budget)
            spent = reviewed_amount = unreviewed_amount = 0.0
            count = reviewed_count = unreviewed_count = 0
            for category, reviewed, n, amount in rows_cache[cache_key]:
                if category not in resolved:
                    resolved[category] = blueprint.resolve_category(category)
                if keys is not None and resolved[category] not in keys:
                    continue
                spent += amount
                count += n
                if reviewed:
                    reviewed_amount, reviewed_count = reviewed_amount + amount, reviewed_count + n
                else:
                    unreviewed_amount, unreviewed_count = unreviewed_amount + amount, unreviewed_count + n
            elapsed = elapsed_share(start, end, today)
            status, pace = budget_status(budget.flow, spent, budget.amount, elapsed)
            items.append({
                "key": budget.key,
                "label": budget.label or blueprint.budget_target_label(budget) or "",
                "scope": budget.scope,
                "target": {"category": budget.category, "group": budget.group, "dimension": budget.dimension, "value": budget.value},
                "target_label": blueprint.budget_target_label(budget),
                "flow": budget.flow,
                "period": budget.period,
                "period_start": start.isoformat(),
                "period_end": end.isoformat(),
                "amount": round(budget.amount, 2),
                "spent": round(spent, 2),
                "remaining": round(budget.amount - spent, 2),
                "ratio": round(spent / budget.amount, 4) if budget.amount else 0.0,
                "elapsed": elapsed,
                "expected": round(budget.amount * elapsed, 2),
                "status": status,
                "pace": pace,
                "transaction_count": count,
                "coverage": coverage_totals(reviewed_amount, unreviewed_amount, reviewed_count, unreviewed_count),
                "note": budget.note,
            })
        return {
            "workspace_id": self.workspace_id,
            "month": month,
            "as_of": today.isoformat(),
            "currency": blueprint.currency,
            "items": items,
            "summary": {
                "count": len(items),
                "over": sum(1 for i in items if i["status"] == "over"),
                "warning": sum(1 for i in items if i["status"] == "warning"),
                "behind": sum(1 for i in items if i["status"] == "behind"),
            },
        }

    def category_usage(self) -> List[Dict[str, Any]]:
        """Every category text found in the transactions, with the blueprint key it resolves to (None: not in it)."""
        blueprint = self._blueprint()
        rows = (
            self.session.query(Transaction.category, func.count(Transaction.id), func.sum(Transaction.amount))
            .filter(Transaction.is_transfer.is_(False))
            .group_by(Transaction.category)
            .all()
        )
        usage = [
            {
                "category": text,
                "key": blueprint.resolve_category(text),
                "transactions": count,
                "net_amount": round(total or 0.0, 2),
            }
            for text, count, total in rows
        ]
        return sorted(usage, key=lambda u: (u["key"] is not None, -u["transactions"], u["category"]))
