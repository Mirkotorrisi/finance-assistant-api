"""Budgets in the blueprint (a target per period on a category, a group, a dimension value or everything), the
dimension tags categories carry, and the status endpoint that measures them against the transactions."""

import datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import app
from src.blueprint import Blueprint, build_template, diff_blueprints
from src.services.spending_report_service import budget_period, budget_status, elapsed_share

BLUEPRINT = {
    "name": "Casa",
    "categories": [
        {"key": "home", "label": "Casa", "dimensions": {"necessity": "essential"}, "children": [
            {"key": "utilities", "label": "Utenze"},
            {"key": "rent", "label": "Affitto"},
        ]},
        {"key": "food", "label": "Alimentari", "dimensions": {"necessity": "essential"}},
        {"key": "leisure", "label": "Svago", "dimensions": {"necessity": "discretionary"}, "children": [
            {"key": "dining_out", "label": "Ristoranti"},
            {"key": "books", "label": "Libri", "dimensions": {"necessity": "essential"}},  # a child may override
        ]},
        {"key": "salary", "label": "Stipendio", "kind": "income"},
    ],
    "groups": [{"key": "minchiate", "label": "Minchiate", "members": ["leisure"]}],
    "dimensions": [{"key": "necessity", "label": "Necessità", "values": [
        {"key": "essential", "label": "Necessaria"}, {"key": "discretionary", "label": "Superflua"},
    ]}],
    "budgets": [
        {"key": "utilities_budget", "category": "utilities", "amount": 100, "period": "monthly"},
        {"key": "fun", "label": "Divertimento", "group": "minchiate", "amount": 200},
        {"key": "wants", "dimension": "necessity", "value": "discretionary", "amount": 1000, "period": "yearly"},
        {"key": "everything", "amount": 1000},
        {"key": "pay", "flow": "income", "category": "salary", "amount": 2000},
    ],
}


def make(**changes):
    return Blueprint.model_validate({**BLUEPRINT, **changes})


# ── schema ───────────────────────────────────────────────────────────────────

def test_budgets_and_dimension_tags_round_trip_and_resolve():
    bp = make()
    assert [b.scope for b in bp.budgets] == ["category", "group", "dimension", "total", "category"]
    assert bp.dimension_value_of("utilities", "necessity") == "essential"  # inherited from "home"
    assert bp.dimension_value_of("dining_out", "necessity") == "discretionary"
    assert bp.dimension_value_of("books", "necessity") == "essential"  # the child's own value wins
    assert bp.dimension_value_of("salary", "necessity") is None
    assert bp.dimension_categories("necessity", "discretionary") == {"leisure", "dining_out"}
    by_key = {b.key: b for b in bp.budgets}
    assert bp.budget_categories(by_key["utilities_budget"]) == {"utilities"}
    assert bp.budget_categories(by_key["fun"]) == {"leisure", "dining_out", "books"}
    assert bp.budget_categories(by_key["wants"]) == {"leisure", "dining_out"}
    assert bp.budget_categories(by_key["everything"]) is None
    assert bp.budget_target_label(by_key["utilities_budget"]) == "Utenze"
    assert bp.budget_target_label(by_key["fun"]) == "Minchiate"
    assert bp.budget_target_label(by_key["wants"]) == "Necessità: Superflua"
    assert bp.budget_target_label(by_key["everything"]) is None
    assert Blueprint.model_validate(bp.to_json()) == bp


@pytest.mark.parametrize(
    "budget,message",
    [
        ({"key": "x", "category": "utilities", "group": "minchiate", "amount": 1}, "one of a category"),
        ({"key": "x", "dimension": "necessity", "amount": 1}, "both a dimension and a value"),
        ({"key": "x", "category": "nope", "amount": 1}, "unknown category"),
        ({"key": "x", "group": "nope", "amount": 1}, "unknown group"),
        ({"key": "x", "dimension": "nope", "value": "essential", "amount": 1}, "unknown dimension"),
        ({"key": "x", "dimension": "necessity", "value": "nope", "amount": 1}, "unknown value"),
        ({"key": "x", "amount": 0}, "greater than 0"),
        ({"key": "Bad Key", "amount": 1}, "budget key"),
    ],
)
def test_invalid_budgets_are_rejected(budget, message):
    with pytest.raises(ValidationError, match=message):
        make(budgets=[budget])


def test_duplicate_budget_keys_and_unknown_dimension_tags_are_rejected():
    with pytest.raises(ValidationError, match="duplicate budget"):
        make(budgets=[{"key": "a", "amount": 1}, {"key": "a", "amount": 2}])
    with pytest.raises(ValidationError, match="unknown dimension 'size'"):
        make(categories=[{"key": "c", "label": "C", "dimensions": {"size": "big"}}], groups=[], budgets=[])
    with pytest.raises(ValidationError, match="unknown value 'huge'"):
        make(categories=[{"key": "c", "label": "C", "dimensions": {"necessity": "huge"}}], groups=[], budgets=[])


def test_templates_tag_categories_on_the_necessity_dimension():
    for key in ("personal", "family"):
        bp = build_template(key)
        assert "necessity" in {d.key for d in bp.dimensions}
        assert bp.dimension_value_of("dining_out", "necessity") == "discretionary"  # inherited from leisure
        assert bp.dimension_value_of("utilities", "necessity") == "essential"
        assert bp.budgets == []  # amounts are the user's own
    assert build_template("family").dimension_value_of("school", "necessity") == "essential"
    assert build_template("personal", "en").dimensions[0].values[1].label == "Discretionary"


def test_the_diff_reports_budgets_and_dimension_tags():
    old = make()
    changed = {**BLUEPRINT, "budgets": [
        {"key": "utilities_budget", "category": "utilities", "amount": 120, "period": "monthly"},  # amount changed
        {"key": "fun", "label": "Divertimento", "group": "minchiate", "amount": 200},
        {"key": "new_one", "amount": 50},
    ]}
    changed["categories"] = [dict(c, dimensions={"necessity": "discretionary"}) if c["key"] == "food" else c for c in BLUEPRINT["categories"]]
    diff = diff_blueprints(old, Blueprint.model_validate(changed))
    assert diff["budgets"] == {"added": ["new_one"], "removed": ["everything", "pay", "wants"], "changed": ["utilities_budget"]}
    assert diff["categories"]["dimensions_changed"] == ["food"]
    assert diff["is_empty"] is False
    only_tag = Blueprint.model_validate({**BLUEPRINT, "categories": changed["categories"]})
    tag_diff = diff_blueprints(old, only_tag)
    assert tag_diff["is_empty"] is False and tag_diff["budgets"] == {"added": [], "removed": [], "changed": []}
    assert diff_blueprints(old, make())["is_empty"] is True


# ── the arithmetic ───────────────────────────────────────────────────────────

def test_period_bounds_and_elapsed_share():
    march = datetime.date(2024, 3, 1)
    assert budget_period("monthly", march) == (datetime.date(2024, 3, 1), datetime.date(2024, 3, 31))
    assert budget_period("yearly", march) == (datetime.date(2024, 1, 1), datetime.date(2024, 12, 31))
    start, end = budget_period("monthly", march)
    assert elapsed_share(start, end, datetime.date(2024, 2, 20)) == 0.0
    assert elapsed_share(start, end, datetime.date(2024, 3, 1)) == round(1 / 31, 4)
    assert elapsed_share(start, end, datetime.date(2024, 3, 31)) == 1.0
    assert elapsed_share(start, end, datetime.date(2024, 5, 1)) == 1.0


def test_status_and_pace():
    assert budget_status("expense", 50, 100, 0.5) == ("ok", "on_track")
    assert budget_status("expense", 85, 100, 1.0) == ("warning", "behind")  # under pace, yet near the cap
    assert budget_status("expense", 85, 100, 0.5) == ("warning", "ahead")
    assert budget_status("expense", 100.004, 100, 1.0) == ("warning", "on_track")  # cents, not floats: not over
    assert budget_status("expense", 101, 100, 1.0) == ("over", "on_track")
    assert budget_status("expense", 10, 100, 0.5) == ("ok", "behind")
    assert budget_status("income", 2000, 2000, 0.3) == ("reached", "ahead")
    assert budget_status("income", 1000, 2000, 0.5) == ("on_track", "on_track")
    assert budget_status("income", 200, 2000, 0.5) == ("behind", "behind")
    assert budget_status("expense", 0, 0, 1.0) == ("ok", "behind")


# ── the endpoint ─────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, headers, category, amount, date, **extra):
    r = client.post("/api/transactions", json={"amount": amount, "category": category, "description": "x", "date": date, **extra}, headers=headers)
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_budget_status_measures_each_scope_over_its_period(client):
    ws = client.post("/api/workspaces", json={"name": "P", "blueprint": BLUEPRINT}).json()
    headers = {"X-Workspace-Id": str(ws["id"])}
    add(client, headers, "utilities", -60, "2024-03-05")
    add(client, headers, "Utenze", -30, "2024-03-20")  # the label resolves to the same key
    add(client, headers, "rent", -500, "2024-03-01")
    add(client, headers, "dining_out", -150, "2024-03-10")
    add(client, headers, "books", -20, "2024-03-11")  # in the group, but essential on the dimension
    add(client, headers, "dining_out", -700, "2024-01-15")  # same year, other month: counts in the yearly budget only
    add(client, headers, "utilities", -999, "2024-02-28")  # previous month: never
    add(client, headers, "salary", 1500, "2024-03-27")
    transfer = add(client, headers, "utilities", -400, "2024-03-15")
    client.put(f"/api/transactions/{transfer['id']}", json={"is_transfer": True}, headers=headers)

    res = client.get("/api/reports/budgets?month=2024-03", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["month"] == "2024-03" and body["currency"] == "EUR"
    items = {i["key"]: i for i in body["items"]}
    utilities = items["utilities_budget"]
    assert (utilities["spent"], utilities["amount"], utilities["remaining"]) == (90.0, 100.0, 10.0)
    assert (utilities["status"], utilities["elapsed"], utilities["expected"]) == ("warning", 1.0, 100.0)
    assert (utilities["period_start"], utilities["period_end"]) == ("2024-03-01", "2024-03-31")
    assert utilities["label"] == "Utenze" and utilities["scope"] == "category" and utilities["transaction_count"] == 2
    assert utilities["coverage"]["total"] == 90.0
    fun = items["fun"]
    assert fun["label"] == "Divertimento" and fun["target_label"] == "Minchiate"
    assert fun["spent"] == 170.0 and fun["status"] == "warning" and fun["scope"] == "group"
    wants = items["wants"]
    assert wants["period"] == "yearly" and (wants["period_start"], wants["period_end"]) == ("2024-01-01", "2024-12-31")
    assert wants["spent"] == 850.0 and wants["status"] == "warning" and wants["label"] == "Necessità: Superflua"
    everything = items["everything"]
    assert everything["scope"] == "total" and everything["spent"] == 760.0 and everything["status"] == "ok"
    assert everything["target_label"] is None and everything["label"] == ""
    pay = items["pay"]
    assert pay["flow"] == "income" and pay["spent"] == 1500.0 and pay["status"] == "behind" and pay["remaining"] == 500.0
    assert body["summary"] == {"count": 5, "over": 0, "warning": 3, "behind": 1}

    assert client.get("/api/reports/budgets?month=2024-3", headers=headers).status_code == 400
    # the default month is the current one, so a project without budgets answers an empty list
    empty = client.post("/api/workspaces", json={"name": "E", "blueprint": {"name": "E", "categories": [{"key": "a", "label": "A"}]}}).json()
    body = client.get("/api/reports/budgets", headers={"X-Workspace-Id": str(empty["id"])}).json()
    assert body["items"] == [] and body["month"] == datetime.date.today().strftime("%Y-%m")


def test_a_budget_on_a_removed_category_is_refused_at_save(client):
    ws = client.post("/api/workspaces", json={"name": "P", "blueprint": BLUEPRINT}).json()
    broken = {**BLUEPRINT, "categories": [c for c in BLUEPRINT["categories"] if c["key"] != "food"],
              "budgets": [{"key": "food_budget", "category": "food", "amount": 300}]}
    res = client.put(f"/api/workspaces/{ws['id']}/blueprint", json=broken)
    assert res.status_code == 422 and "unknown category 'food'" in res.text
    preview = client.post(f"/api/workspaces/{ws['id']}/blueprint/preview", json={**BLUEPRINT, "budgets": []})
    assert preview.status_code == 200 and preview.json()["diff"]["budgets"]["removed"] == ["everything", "fun", "pay", "utilities_budget", "wants"]
