"""Blueprint: the declarative document that says how a project's spending is organised.

A blueprint holds a category tree (stable keys, labels editable), named groups that span categories
(e.g. a "minchiate" group), cross-cutting dimensions (e.g. "per chi": figli / casa; a category is tagged with a
value, its children inherit it), budgets (a spending or income target per period on a category, a group, a dimension
value or everything), saved report views, seed merchant rules and free-text instructions for the classifier. It is
validated here and stored as JSON on the workspace.
"""

from __future__ import annotations

import re
import unicodedata
import datetime
from typing import Any, Dict, List, Literal, Optional, Set

from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = 1
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")  # a colour the user picked: sRGB hex, the only form a colour input gives
MAX_DEPTH = 4
MAX_CATEGORIES = 500


def slugify(text: str) -> str:
    """Lowercase ascii key: 'Spese d\'ufficio' -> 'spese_d_ufficio'."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")
    return slug[:64] or "x"


def _check_key(value: str, what: str) -> str:
    if not KEY_RE.match(value):
        raise ValueError(f"{what} key {value!r} must be lowercase letters, digits or underscores (max 64)")
    return value


def _check_color(value: Optional[str], what: str) -> Optional[str]:
    if value is None:
        return None
    if not COLOR_RE.match(value):
        raise ValueError(f"{what} colour {value!r} must be a hex colour like #4f7fd9")
    return value.lower()


class CategoryNode(BaseModel):
    key: str
    label: str = Field(min_length=1, max_length=120)
    description: str = ""
    examples: List[str] = Field(default_factory=list)
    # Other names the same category is known by in the data (old labels, bank spellings). Renaming a label
    # in the editor keeps the old one here, so existing transactions keep resolving without being rewritten.
    aliases: List[str] = Field(default_factory=list)
    # "investment": money moved into securities. It is tracked apart (portfolio, realised result) and never counts
    # as spending or income: buying shares is not consuming, and selling them is not earning.
    kind: Literal["expense", "income", "investment"] = "expense"
    attributes: Dict[str, Any] = Field(default_factory=dict)  # free extension point, e.g. {"deductible": true}
    # Where this category sits on each dimension: dimension key -> value key (e.g. {"necessity": "essential"}).
    # Children inherit their parent's values unless they set their own.
    dimensions: Dict[str, str] = Field(default_factory=dict)
    # The category's colour in every chart (hex). Children without one take their parent's; None = the palette decides.
    color: Optional[str] = None
    children: List["CategoryNode"] = Field(default_factory=list)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "category")

    @field_validator("color")
    @classmethod
    def _color(cls, v: Optional[str]) -> Optional[str]:
        return _check_color(v, "category")


class Group(BaseModel):
    key: str
    label: str = Field(min_length=1, max_length=120)
    description: str = ""
    members: List[str] = Field(default_factory=list)  # category keys; a parent includes its descendants

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "group")


class DimensionValue(BaseModel):
    key: str
    label: str = Field(min_length=1, max_length=120)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "dimension value")


class Dimension(BaseModel):
    key: str
    label: str = Field(min_length=1, max_length=120)
    description: str = ""
    values: List[DimensionValue] = Field(min_length=1)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "dimension")


class Rule(BaseModel):
    pattern: str = Field(min_length=1, max_length=200)
    category: str


class Report(BaseModel):
    """A saved view: either a group or an explicit list of categories."""

    key: str
    label: str = Field(min_length=1, max_length=120)
    group: Optional[str] = None
    categories: List[str] = Field(default_factory=list)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "report")


class Budget(BaseModel):
    """A target amount per period for a slice of the spending (or of the income).

    The slice is one of: a category (with everything below it), a group, a value of a dimension (every category
    tagged with it), or nothing set = the whole flow. The status against the transactions is computed by
    ``SpendingReportService.budgets``; the blueprint only stores the intent.
    """

    key: str
    label: str = Field(default="", max_length=120)  # empty: the app shows the target's own label
    category: Optional[str] = None
    group: Optional[str] = None
    dimension: Optional[str] = None
    value: Optional[str] = None
    amount: float = Field(gt=0)
    period: Literal["monthly", "yearly"] = "monthly"
    flow: Literal["expense", "income"] = "expense"
    note: str = Field(default="", max_length=500)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "budget")

    @model_validator(mode="after")
    def _one_target(self) -> "Budget":
        targets = [t for t in (self.category, self.group, self.dimension) if t]
        if len(targets) > 1:
            raise ValueError(f"budget {self.key!r} must target one of a category, a group or a dimension value")
        if (self.dimension is None) != (self.value is None):
            raise ValueError(f"budget {self.key!r} needs both a dimension and a value")
        return self

    @property
    def scope(self) -> str:
        if self.category:
            return "category"
        if self.group:
            return "group"
        if self.dimension:
            return "dimension"
        return "total"


class Settings(BaseModel):
    detect_transfers: bool = True


CHART_KINDS = ("pie", "bar", "stacked_bar", "line", "bubble", "treemap", "sunburst", "table")
LEVEL_KINDS = ("category", "group", "dimension", "account", "month", "merchant", "flow")
CHART_RANGES = ("this_month", "last_month", "last_3_months", "last_6_months", "last_12_months", "this_year", "last_year", "all", "custom")
MAX_CHART_LEVELS = 10


class ChartLevel(BaseModel):
    """One level of a chart's nesting: what the amounts are split by at that depth."""

    by: Literal["category", "group", "dimension", "account", "month", "merchant", "flow"]
    dimension: Optional[str] = None  # by=dimension: which one
    # by=category: 1 = the top of the tree, 2 = the level below... None = the category as recorded (the leaf).
    # A category shallower than the depth asked stays itself.
    depth: Optional[int] = Field(default=None, ge=1, le=MAX_DEPTH)
    limit: Optional[int] = Field(default=None, ge=1, le=100)  # keep the largest N, fold the rest into "other"

    @model_validator(mode="after")
    def _consistent(self) -> "ChartLevel":
        if self.by == "dimension" and not self.dimension:
            raise ValueError("a dimension level needs 'dimension'")
        if self.by != "dimension" and self.dimension:
            raise ValueError("'dimension' only applies to a dimension level")
        if self.by != "category" and self.depth is not None:
            raise ValueError("'depth' only applies to a category level")
        return self


class ChartFilters(BaseModel):
    accounts: List[int] = Field(default_factory=list)
    categories: List[str] = Field(default_factory=list)  # each with everything below it
    groups: List[str] = Field(default_factory=list)
    dimension_values: Dict[str, List[str]] = Field(default_factory=dict)  # dimension key -> accepted values


class ChartSpec(BaseModel):
    """A chart as a document: which transactions, split by which levels (as many as wanted), drawn how.

    The user never writes one by hand: templates ship with some, the assistant proposes them, the dashboard's
    builder edits them. ``POST /api/reports/chart`` runs one and answers a tree of amounts.
    """

    key: str
    label: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    kind: Literal["pie", "bar", "stacked_bar", "line", "bubble", "treemap", "sunburst", "table"] = "bar"
    flow: Literal["expense", "income", "both"] = "expense"
    range: Literal["this_month", "last_month", "last_3_months", "last_6_months", "last_12_months", "this_year", "last_year", "all", "custom"] = "last_12_months"
    start: Optional[datetime.date] = None  # range=custom
    end: Optional[datetime.date] = None
    filters: ChartFilters = Field(default_factory=ChartFilters)
    levels: List[ChartLevel] = Field(min_length=1, max_length=MAX_CHART_LEVELS)
    measure: Literal["amount", "share", "monthly_average", "count"] = "amount"
    compare: Literal["none", "budget", "previous_period"] = "none"
    size: Literal["sm", "md", "lg"] = "md"
    # The user's colours for this chart: node key (a category, group, dimension value, account id, merchant,
    # month, "expense"/"income", "_other") -> hex. They win over the categories' own colours; anything else is the palette's.
    colors: Dict[str, str] = Field(default_factory=dict)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        return _check_key(v, "chart")

    @field_validator("colors")
    @classmethod
    def _colors(cls, v: Dict[str, str]) -> Dict[str, str]:
        if len(v) > 200:
            raise ValueError("a chart can colour at most 200 parts")
        out: Dict[str, str] = {}
        for k, c in v.items():
            checked = _check_color(c, f"chart part {k!r}")
            if k and checked:
                out[k] = checked
        return out

    @model_validator(mode="after")
    def _consistent(self) -> "ChartSpec":
        if self.range == "custom" and (self.start is None or self.end is None):
            raise ValueError(f"chart {self.key!r}: a custom range needs 'start' and 'end'")
        if self.start and self.end and self.start > self.end:
            raise ValueError(f"chart {self.key!r}: 'start' is after 'end'")
        if sum(1 for lv in self.levels if lv.by == "month") > 1:
            raise ValueError(f"chart {self.key!r}: at most one month level")
        if self.flow != "both" and any(lv.by == "flow" for lv in self.levels):
            raise ValueError(f"chart {self.key!r}: a flow level needs flow 'both'")
        return self


class Blueprint(BaseModel):
    schema_version: Literal[1] = SCHEMA_VERSION
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    instructions: str = Field(default="", max_length=4000)
    categories: List[CategoryNode] = Field(default_factory=list)
    groups: List[Group] = Field(default_factory=list)
    dimensions: List[Dimension] = Field(default_factory=list)
    reports: List[Report] = Field(default_factory=list)
    budgets: List[Budget] = Field(default_factory=list)
    charts: List[ChartSpec] = Field(default_factory=list)
    rules: List[Rule] = Field(default_factory=list)
    settings: Settings = Field(default_factory=Settings)

    # ------------------------------------------------------------------ validation

    @model_validator(mode="after")
    def _validate_references(self) -> "Blueprint":
        seen: Set[str] = set()

        def walk(nodes: List[CategoryNode], depth: int) -> None:
            if depth > MAX_DEPTH:
                raise ValueError(f"category tree is deeper than {MAX_DEPTH} levels")
            for node in nodes:
                if node.key in seen:
                    raise ValueError(f"duplicate category key {node.key!r}")
                seen.add(node.key)
                walk(node.children, depth + 1)

        walk(self.categories, 1)
        if len(seen) > MAX_CATEGORIES:
            raise ValueError(f"too many categories (max {MAX_CATEGORIES})")

        def unique(keys: List[str], what: str) -> None:
            dupes = {k for k in keys if keys.count(k) > 1}
            if dupes:
                raise ValueError(f"duplicate {what} key(s): {', '.join(sorted(dupes))}")

        unique([g.key for g in self.groups], "group")
        unique([d.key for d in self.dimensions], "dimension")
        unique([r.key for r in self.reports], "report")
        unique([b.key for b in self.budgets], "budget")
        unique([c.key for c in self.charts], "chart")
        dimension_values = {d.key: {v.key for v in d.values} for d in self.dimensions}
        for dim in self.dimensions:
            unique([v.key for v in dim.values], f"value of dimension {dim.key!r}")
        for key, node in self.nodes().items():
            for dim_key, value_key in node.dimensions.items():
                if dim_key not in dimension_values:
                    raise ValueError(f"category {key!r} references unknown dimension {dim_key!r}")
                if value_key not in dimension_values[dim_key]:
                    raise ValueError(f"category {key!r} references unknown value {value_key!r} of dimension {dim_key!r}")

        for group in self.groups:
            for member in group.members:
                if member not in seen:
                    raise ValueError(f"group {group.key!r} references unknown category {member!r}")
        for rule in self.rules:
            if rule.category not in seen:
                raise ValueError(f"rule {rule.pattern!r} points to unknown category {rule.category!r}")
        group_keys = {g.key for g in self.groups}
        for report in self.reports:
            if report.group is not None and report.group not in group_keys:
                raise ValueError(f"report {report.key!r} references unknown group {report.group!r}")
            if report.group is None and not report.categories:
                raise ValueError(f"report {report.key!r} needs a group or a list of categories")
            for cat in report.categories:
                if cat not in seen:
                    raise ValueError(f"report {report.key!r} references unknown category {cat!r}")
        for budget in self.budgets:
            if budget.category is not None and budget.category not in seen:
                raise ValueError(f"budget {budget.key!r} references unknown category {budget.category!r}")
            if budget.group is not None and budget.group not in group_keys:
                raise ValueError(f"budget {budget.key!r} references unknown group {budget.group!r}")
            if budget.dimension is not None:
                if budget.dimension not in dimension_values:
                    raise ValueError(f"budget {budget.key!r} references unknown dimension {budget.dimension!r}")
                if budget.value not in dimension_values[budget.dimension]:
                    raise ValueError(f"budget {budget.key!r} references unknown value {budget.value!r} of dimension {budget.dimension!r}")
        for chart in self.charts:
            self.check_chart(chart)
        return self

    def check_chart(self, chart: ChartSpec) -> None:
        """Raise ValueError when a chart spec refers to a dimension, category or group this blueprint lacks."""
        seen = set(self.nodes())
        group_keys = {g.key for g in self.groups}
        dimension_values = {d.key: {v.key for v in d.values} for d in self.dimensions}
        for level in chart.levels:
            if level.by == "dimension" and level.dimension not in dimension_values:
                raise ValueError(f"chart {chart.key!r} references unknown dimension {level.dimension!r}")
        for cat in chart.filters.categories:
            if cat not in seen:
                raise ValueError(f"chart {chart.key!r} filters on unknown category {cat!r}")
        for g in chart.filters.groups:
            if g not in group_keys:
                raise ValueError(f"chart {chart.key!r} filters on unknown group {g!r}")
        for dim_key, values in chart.filters.dimension_values.items():
            if dim_key not in dimension_values:
                raise ValueError(f"chart {chart.key!r} filters on unknown dimension {dim_key!r}")
            for v in values:
                if v not in dimension_values[dim_key]:
                    raise ValueError(f"chart {chart.key!r} filters on unknown value {v!r} of dimension {dim_key!r}")

    # ------------------------------------------------------------------ navigation

    def nodes(self) -> Dict[str, CategoryNode]:
        """Every category by key."""
        out: Dict[str, CategoryNode] = {}

        def walk(items: List[CategoryNode]) -> None:
            for n in items:
                out[n.key] = n
                walk(n.children)

        walk(self.categories)
        return out

    def parents(self) -> Dict[str, Optional[str]]:
        out: Dict[str, Optional[str]] = {}

        def walk(items: List[CategoryNode], parent: Optional[str]) -> None:
            for n in items:
                out[n.key] = parent
                walk(n.children, n.key)

        walk(self.categories, None)
        return out

    def leaf_keys(self) -> List[str]:
        return [k for k, n in self.nodes().items() if not n.children]

    def descendants(self, key: str) -> Set[str]:
        """``key`` plus every category below it."""
        node = self.nodes().get(key)
        if node is None:
            return set()
        found = {key}
        for child in node.children:
            found |= self.descendants(child.key)
        return found

    def investment_keys(self) -> Set[str]:
        """Keys of the categories whose kind is ``investment``, and of everything below them."""
        keys: Set[str] = set()
        for key, node in self.nodes().items():
            if node.kind == "investment":
                keys |= self.descendants(key)
        return keys

    def group_categories(self, group_key: str) -> Set[str]:
        group = next((g for g in self.groups if g.key == group_key), None)
        if group is None:
            return set()
        keys: Set[str] = set()
        for member in group.members:
            keys |= self.descendants(member)
        return keys

    def groups_of(self, category_key: str) -> List[str]:
        return [g.key for g in self.groups if category_key in self.group_categories(g.key)]

    def dimension_value_of(self, category_key: str, dimension_key: str) -> Optional[str]:
        """The value a category has on a dimension: its own, else the nearest ancestor's, else None."""
        nodes, parents = self.nodes(), self.parents()
        key: Optional[str] = category_key
        while key is not None:
            node = nodes.get(key)
            if node is None:
                return None
            if dimension_key in node.dimensions:
                return node.dimensions[dimension_key]
            key = parents.get(key)
        return None

    def dimension_categories(self, dimension_key: str, value_key: str) -> Set[str]:
        """Every category (inheritance applied) that sits on ``value_key`` of ``dimension_key``."""
        return {k for k in self.nodes() if self.dimension_value_of(k, dimension_key) == value_key}

    def budget_categories(self, budget: Budget) -> Optional[Set[str]]:
        """The category keys a budget covers; None when it covers the whole flow."""
        if budget.category is not None:
            return self.descendants(budget.category)
        if budget.group is not None:
            return self.group_categories(budget.group)
        if budget.dimension is not None and budget.value is not None:
            return self.dimension_categories(budget.dimension, budget.value)
        return None

    def budget_target_label(self, budget: Budget) -> Optional[str]:
        """The label of what a budget targets (category, group or dimension value); None for the whole flow."""
        if budget.category is not None:
            node = self.nodes().get(budget.category)
            return node.label if node else budget.category
        if budget.group is not None:
            group = next((g for g in self.groups if g.key == budget.group), None)
            return group.label if group else budget.group
        if budget.dimension is not None:
            dim = next((d for d in self.dimensions if d.key == budget.dimension), None)
            value = next((v for v in dim.values if v.key == budget.value), None) if dim else None
            return f"{dim.label}: {value.label}" if dim and value else f"{budget.dimension}: {budget.value}"
        return None

    def resolve_category(self, text: str) -> Optional[str]:
        """Category key for a free-text category name (matches key, label or alias, ignoring case/accents)."""
        wanted = slugify(text)
        nodes = self.nodes()
        if wanted in nodes:
            return wanted
        for key, node in nodes.items():
            if slugify(node.label) == wanted or any(slugify(alias) == wanted for alias in node.aliases):
                return key
        return None

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_category_names(cls, name: str, names: List[str]) -> "Blueprint":
        """A flat blueprint from category names found in existing data."""
        seen: Dict[str, str] = {}
        for raw in names:
            if raw and slugify(raw) not in seen:
                seen[slugify(raw)] = raw.strip()
        return cls(
            name=name,
            categories=[CategoryNode(key=k, label=label) for k, label in sorted(seen.items())],
        )

    def to_json(self) -> Dict[str, Any]:
        return self.model_dump(mode="json")
