"""Charts as documents: run a blueprint ``ChartSpec`` over the workspace's transactions.

A spec says which transactions (flow, range, filters) and how to nest them (``levels``: category at a depth, group,
dimension, account, month, merchant, flow: as many as wanted, in order). The answer is a tree of amounts summed by
the database, each node with its count, share and coverage; optional comparisons attach the matching budget or the
same slice of the previous period. Transfers between own accounts and investments are never counted, as in the
spending report.
"""

import calendar
import datetime
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import extract, func
from sqlalchemy.orm import Session

from src.blueprint import Blueprint, ChartSpec
from src.database.models import Account, Transaction, Workspace
from src.services.coverage import coverage_totals
from src.services.investments import investment_texts, not_investment
from src.services.merchant import merchant_key

OTHER_KEY = "_other"
UNGROUPED_KEY = "_ungrouped"
UNTAGGED_KEY = "_untagged"
NO_ACCOUNT_KEY = "_no_account"
FLOW_LABELS = {"expense": "Uscite", "income": "Entrate"}


def month_add(day: datetime.date, months: int) -> datetime.date:
    """The first of the month ``months`` after (or before) ``day``'s month."""
    index = day.year * 12 + (day.month - 1) + months
    return datetime.date(index // 12, index % 12 + 1, 1)


def month_end(day: datetime.date) -> datetime.date:
    return datetime.date(day.year, day.month, calendar.monthrange(day.year, day.month)[1])


def chart_range(
    name: str,
    start: Optional[datetime.date],
    end: Optional[datetime.date],
    today: datetime.date,
    first_day: Optional[datetime.date] = None,
) -> Tuple[datetime.date, datetime.date]:
    """The calendar bounds of a spec's range as of ``today``; ``all`` starts at the first transaction (``first_day``)."""
    this_month = today.replace(day=1)
    if name == "custom":
        assert start is not None and end is not None
        return start, end
    if name == "this_month":
        return this_month, month_end(this_month)
    if name == "last_month":
        last = month_add(this_month, -1)
        return last, month_end(last)
    if name == "last_3_months":
        return month_add(this_month, -2), month_end(this_month)
    if name == "last_6_months":
        return month_add(this_month, -5), month_end(this_month)
    if name == "last_12_months":
        return month_add(this_month, -11), month_end(this_month)
    if name == "this_year":
        return datetime.date(today.year, 1, 1), datetime.date(today.year, 12, 31)
    if name == "last_year":
        return datetime.date(today.year - 1, 1, 1), datetime.date(today.year - 1, 12, 31)
    if name == "all":
        return (first_day or this_month).replace(day=1), month_end(this_month)
    raise ValueError(f"unknown range {name!r}")


def months_in(start: datetime.date, end: datetime.date) -> int:
    """How many calendar months [start, end] touches (at least 1)."""
    return max(1, (end.year - start.year) * 12 + end.month - start.month + 1)


def previous_range(start: datetime.date, end: datetime.date) -> Tuple[datetime.date, datetime.date]:
    """The period of the same length that ends the day before ``start`` (whole months stay whole months)."""
    if start.day == 1 and end == month_end(end):
        n = months_in(start, end)
        prev_start = month_add(start, -n)
        return prev_start, month_end(month_add(prev_start, n - 1))
    length = (end - start).days + 1
    return start - datetime.timedelta(days=length), start - datetime.timedelta(days=1)


def category_colors(blueprint: Blueprint) -> Dict[str, str]:
    """Category key -> hex colour, a child without its own colour taking the nearest ancestor's."""
    out: Dict[str, str] = {}

    def walk(nodes, inherited: Optional[str]) -> None:
        for n in nodes:
            color = n.color or inherited
            if color:
                out[n.key] = color
            walk(n.children, color)

    walk(blueprint.categories, None)
    return out


class _Node:
    __slots__ = ("key", "label", "amount", "count", "reviewed", "unreviewed", "children", "meta")

    def __init__(self, key: str, label: str, meta: Optional[Dict[str, Any]] = None):
        self.key, self.label, self.meta = key, label, meta or {}
        self.amount = self.reviewed = self.unreviewed = 0.0
        self.count = 0
        self.children: Dict[str, "_Node"] = {}

    def child(self, key: str, label: str, meta: Optional[Dict[str, Any]] = None) -> "_Node":
        node = self.children.get(key)
        if node is None:
            node = self.children[key] = _Node(key, label, meta)
        return node

    def add(self, amount: float, count: int, reviewed: bool) -> None:
        self.amount += amount
        self.count += count
        if reviewed:
            self.reviewed += amount
        else:
            self.unreviewed += amount


class ChartService:
    def __init__(self, session: Session):
        self.session = session
        self.workspace_id: int = session.info["workspace_id"]

    def _blueprint(self) -> Blueprint:
        workspace = self.session.get(Workspace, self.workspace_id)
        return Blueprint.model_validate(workspace.blueprint)

    def run_saved(self, key: str, today: Optional[datetime.date] = None) -> Dict[str, Any]:
        blueprint = self._blueprint()
        spec = next((c for c in blueprint.charts if c.key == key), None)
        if spec is None:
            raise KeyError(key)
        return self.run(spec, today, blueprint)

    def run(self, spec: ChartSpec, today: Optional[datetime.date] = None, blueprint: Optional[Blueprint] = None) -> Dict[str, Any]:
        today = today or datetime.date.today()
        blueprint = blueprint or self._blueprint()
        blueprint.check_chart(spec)  # an ad-hoc spec may name things the blueprint does not have
        first_day = self.session.query(func.min(Transaction.date)).scalar() if spec.range == "all" else None
        start, end = chart_range(spec.range, spec.start, spec.end, today, first_day)
        months = months_in(start, end)
        root = self._aggregate(spec, blueprint, start, end)
        if spec.compare == "previous_period":
            prev_start, prev_end = previous_range(start, end)
            previous = self._aggregate(spec, blueprint, prev_start, prev_end)
            self._attach_previous(root, previous)
        elif spec.compare == "budget":
            self._attach_budgets(root, spec, blueprint, months)
        out = self._serialize(root, spec, months, 1, root.amount, category_colors(blueprint))
        return {
            "workspace_id": self.workspace_id,
            "key": spec.key,
            "label": spec.label,
            "kind": spec.kind,
            "flow": spec.flow,
            "measure": spec.measure,
            "compare": spec.compare,
            "range": spec.range,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "months": months,
            "currency": blueprint.currency,
            "levels": [self._level_label(lv, blueprint) for lv in spec.levels],
            "total": round(root.amount, 2),
            "count": root.count,
            "coverage": coverage_totals(root.reviewed, root.unreviewed, 0, 0),
            "children": out["children"],
            "notes": self._notes(spec),
        }

    # ------------------------------------------------------------------ aggregation

    def _aggregate(self, spec: ChartSpec, blueprint: Blueprint, start: datetime.date, end: datetime.date) -> _Node:
        has_merchant = any(lv.by == "merchant" for lv in spec.levels)
        year, month = extract("year", Transaction.date), extract("month", Transaction.date)
        columns = [Transaction.category, Transaction.account_id, year, month, Transaction.reviewed, Transaction.amount < 0]
        if has_merchant:
            columns.append(Transaction.description)
        query = (
            self.session.query(*columns, func.count(Transaction.id), func.sum(func.abs(Transaction.amount)))
            .filter(
                Transaction.date >= start,
                Transaction.date <= end,
                Transaction.is_transfer.is_(False),
                not_investment(investment_texts(self.session)),
            )
            .group_by(*columns)
        )
        if spec.flow == "expense":
            query = query.filter(Transaction.amount < 0)
        elif spec.flow == "income":
            query = query.filter(Transaction.amount > 0)
        if spec.filters.accounts:
            query = query.filter(Transaction.account_id.in_(spec.filters.accounts))
        rows = query.all()

        nodes = blueprint.nodes()
        parents = blueprint.parents()
        accounts = {a.id: a.name for a in self.session.query(Account).all()}
        group_labels = {g.key: g.label for g in blueprint.groups}
        dimensions = {d.key: d for d in blueprint.dimensions}
        allowed = self._allowed_categories(spec, blueprint)

        root = _Node("root", "")
        for row in rows:
            if has_merchant:
                category, account_id, row_year, row_month, reviewed, is_expense, description, count, amount = row
            else:
                category, account_id, row_year, row_month, reviewed, is_expense, count, amount = row
                description = None
            amount = float(amount or 0.0)
            key = blueprint.resolve_category(category)
            if allowed is not None and key not in allowed:
                continue
            paths: List[List[Tuple[str, str, Dict[str, Any]]]] = [[]]
            for level in spec.levels:
                buckets = self._buckets(level, key, category, nodes, parents, account_id, accounts, group_labels, dimensions, blueprint, row_year, row_month, description, is_expense)
                paths = [path + [b] for path in paths for b in buckets]
            root.add(amount, count, bool(reviewed))
            for path in paths:
                node = root
                for bucket_key, bucket_label, meta in path:
                    node = node.child(bucket_key, bucket_label, meta)
                    node.add(amount, count, bool(reviewed))
        return root

    def _allowed_categories(self, spec: ChartSpec, blueprint: Blueprint) -> Optional[set]:
        """The category keys the filters keep (intersection of the filters given); None when there is no filter."""
        sets = []
        f = spec.filters
        if f.categories:
            keys: set = set()
            for c in f.categories:
                keys |= blueprint.descendants(c)
            sets.append(keys)
        if f.groups:
            keys = set()
            for g in f.groups:
                keys |= blueprint.group_categories(g)
            sets.append(keys)
        for dim_key, values in f.dimension_values.items():
            keys = set()
            for v in values:
                keys |= blueprint.dimension_categories(dim_key, v)
            sets.append(keys)
        if not sets:
            return None
        allowed = sets[0]
        for s in sets[1:]:
            allowed &= s
        return allowed

    @staticmethod
    def _buckets(level, key, category, nodes, parents, account_id, accounts, group_labels, dimensions, blueprint, row_year, row_month, description, is_expense) -> List[Tuple[str, str, Dict[str, Any]]]:
        if level.by == "category":
            if key is None:
                return [(f"?{category}", category or "Senza categoria", {"category": None, "mapped": False})]
            if level.depth is None:
                return [(key, nodes[key].label, {"category": key, "mapped": True})]
            chain: List[str] = []
            cursor: Optional[str] = key
            while cursor is not None:
                chain.append(cursor)
                cursor = parents.get(cursor)
            chain.reverse()  # top of the tree first
            target = chain[min(level.depth, len(chain)) - 1]
            return [(target, nodes[target].label, {"category": target, "mapped": True})]
        if level.by == "group":
            groups = blueprint.groups_of(key) if key else []
            return [(g, group_labels[g], {"group": g}) for g in groups] or [(UNGROUPED_KEY, "Senza gruppo", {"group": None})]
        if level.by == "dimension":
            value = blueprint.dimension_value_of(key, level.dimension) if key else None
            dim = dimensions.get(level.dimension)
            if value is None or dim is None:
                return [(UNTAGGED_KEY, "Senza valore", {"dimension": level.dimension, "value_key": None})]
            label = next((v.label for v in dim.values if v.key == value), value)
            return [(value, label, {"dimension": level.dimension, "value_key": value})]
        if level.by == "account":
            if account_id is None:
                return [(NO_ACCOUNT_KEY, "Senza conto", {"account_id": None})]
            return [(str(account_id), accounts.get(account_id, f"Conto {account_id}"), {"account_id": account_id})]
        if level.by == "month":
            month = f"{int(row_year):04d}-{int(row_month):02d}"
            return [(month, month, {"month": month})]
        if level.by == "merchant":
            m = merchant_key(description)
            return [(m, m.title(), {"merchant": m})]
        flow = "expense" if is_expense else "income"
        return [(flow, FLOW_LABELS[flow], {"flow": flow})]

    # ------------------------------------------------------------------ comparisons

    def _attach_previous(self, node: _Node, previous: _Node) -> None:
        node.meta["previous"] = round(previous.amount, 2)
        for key, child in node.children.items():
            prev_child = previous.children.get(key)
            if prev_child is not None:
                self._attach_previous(child, prev_child)
            else:
                self._mark_previous_zero(child)
        for key, prev_child in previous.children.items():
            if key not in node.children:  # it existed before and vanished: show it at zero
                ghost = node.child(key, prev_child.label, dict(prev_child.meta))
                self._attach_previous(ghost, prev_child)

    def _mark_previous_zero(self, node: _Node) -> None:
        node.meta["previous"] = 0.0
        for child in node.children.values():
            self._mark_previous_zero(child)

    def _attach_budgets(self, root: _Node, spec: ChartSpec, blueprint: Blueprint, months: int) -> None:
        """A node gets the budget whose target is exactly its bucket, scaled to the chart's months."""
        flow = spec.flow if spec.flow != "both" else None

        def scaled(budget) -> float:
            per_month = budget.amount if budget.period == "monthly" else budget.amount / 12
            return round(per_month * months, 2)

        def matches(budget, meta: Dict[str, Any]) -> bool:
            if flow and budget.flow != flow:
                return False
            if budget.scope == "category":
                return meta.get("category") == budget.category
            if budget.scope == "group":
                return meta.get("group") == budget.group
            if budget.scope == "dimension":
                return meta.get("dimension") == budget.dimension and meta.get("value_key") == budget.value
            return False

        def walk(node: _Node) -> None:
            for child in node.children.values():
                budget = next((b for b in blueprint.budgets if matches(b, child.meta)), None)
                if budget is not None:
                    child.meta["budget"] = scaled(budget)
                    child.meta["budget_key"] = budget.key
                walk(child)

        total = next((b for b in blueprint.budgets if b.scope == "total" and (not flow or b.flow == flow)), None)
        if total is not None:
            root.meta["budget"] = scaled(total)
            root.meta["budget_key"] = total.key
        walk(root)

    # ------------------------------------------------------------------ output

    def _serialize(self, node: _Node, spec: ChartSpec, months: int, depth: int, grand_total: float, colors: Dict[str, str]) -> Dict[str, Any]:
        level = spec.levels[depth - 1] if depth - 1 < len(spec.levels) else None
        children = list(node.children.values())
        if level is not None and level.by == "month":
            children.sort(key=lambda c: c.key)
        else:
            children.sort(key=lambda c: (-abs(c.amount), c.label))
        if level is not None and level.limit is not None and len(children) > level.limit:
            keep, rest = children[: level.limit], children[level.limit :]
            other = _Node(OTHER_KEY, "Altro", {"folded": len(rest)})
            for r in rest:
                other.amount += r.amount
                other.count += r.count
                other.reviewed += r.reviewed
                other.unreviewed += r.unreviewed
                if "previous" in r.meta:
                    other.meta["previous"] = round(other.meta.get("previous", 0.0) + r.meta["previous"], 2)
            children = keep + [other]
        out_children = [self._serialize(c, spec, months, depth + 1, grand_total, colors) for c in children]
        value = {
            "amount": round(node.amount, 2),
            "share": round(node.amount / grand_total, 4) if grand_total else 0.0,
            "monthly_average": round(node.amount / months, 2),
            "count": node.count,
        }
        data: Dict[str, Any] = {
            "key": node.key,
            "label": node.label,
            **value,
            "value": value[spec.measure],
            "parent_share": None,  # filled by the parent below
            "coverage": coverage_totals(node.reviewed, node.unreviewed, 0, 0)["reviewed_share"],
            # the chart's own choice for this part, else the category's colour, else None (the UI's palette decides)
            "color": spec.colors.get(node.key) or colors.get(node.meta.get("category") or ""),
            **{k: v for k, v in node.meta.items()},
            "children": out_children,
        }
        for c in out_children:
            c["parent_share"] = round(c["amount"] / node.amount, 4) if node.amount else 0.0
        return data

    @staticmethod
    def _level_label(level, blueprint: Blueprint) -> Dict[str, Any]:
        data = level.model_dump()
        if level.by == "dimension":
            dim = next((d for d in blueprint.dimensions if d.key == level.dimension), None)
            data["label"] = dim.label if dim else level.dimension
        else:
            data["label"] = {"category": "Categoria", "group": "Gruppo", "account": "Conto", "month": "Mese", "merchant": "Esercente", "flow": "Entrate/uscite"}[level.by]
        return data

    @staticmethod
    def _notes(spec: ChartSpec) -> List[str]:
        notes = []
        if any(lv.by == "group" for lv in spec.levels):
            notes.append("A category in several groups counts in each of them, so group amounts may add up to more than the total.")
        if spec.compare == "budget":
            notes.append("Budgets are scaled to the chart's period: a monthly budget times the months shown, a yearly one by twelfths.")
        return notes
