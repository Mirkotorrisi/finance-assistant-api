"""Charts as blueprint documents (``charts``: a ChartSpec with as many nesting levels as wanted) and the endpoint
that runs one over the transactions."""

import datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import app
from src.blueprint import Blueprint, ChartSpec, build_template, diff_blueprints
from src.services.chart_service import chart_range, months_in, previous_range

BLUEPRINT = {
    "name": "Azienda",
    "categories": [
        {"key": "ops", "label": "Operations", "dimensions": {"division": "north"}, "children": [
            {"key": "logistics", "label": "Logistica", "children": [
                {"key": "fuel", "label": "Carburante"},
                {"key": "tolls", "label": "Pedaggi"},
            ]},
            {"key": "warehouse", "label": "Magazzino"},
        ]},
        {"key": "sales_costs", "label": "Commerciale", "dimensions": {"division": "south"}, "children": [
            {"key": "travel", "label": "Trasferte"},
        ]},
        {"key": "revenue", "label": "Ricavi", "kind": "income"},
    ],
    "groups": [{"key": "fixed", "label": "Fissi", "members": ["warehouse", "travel"]}],
    "dimensions": [{"key": "division", "label": "Divisione", "values": [
        {"key": "north", "label": "Nord"}, {"key": "south", "label": "Sud"},
    ]}],
    "budgets": [
        {"key": "fuel_budget", "category": "fuel", "amount": 100, "period": "monthly"},
        {"key": "north_budget", "dimension": "division", "value": "north", "amount": 1200, "period": "yearly"},
        {"key": "all_budget", "amount": 500},
    ],
    "charts": [
        {"key": "deep", "label": "Divisione, area, categoria", "kind": "sunburst", "range": "custom",
         "start": "2024-03-01", "end": "2024-03-31", "compare": "budget",
         "levels": [{"by": "dimension", "dimension": "division"}, {"by": "category", "depth": 2}, {"by": "category"}]},
        {"key": "trend", "label": "Trend", "kind": "bar", "flow": "both", "range": "custom",
         "start": "2024-02-01", "end": "2024-03-31", "levels": [{"by": "month"}, {"by": "flow"}]},
        {"key": "groups", "label": "Gruppi", "kind": "pie", "range": "custom", "start": "2024-03-01", "end": "2024-03-31",
         "levels": [{"by": "group"}]},
    ],
}


def make(**changes):
    return Blueprint.model_validate({**BLUEPRINT, **changes})


# ── schema ───────────────────────────────────────────────────────────────────

def test_chart_specs_validate_their_references_and_shape():
    bp = make()
    assert [c.key for c in bp.charts] == ["deep", "trend", "groups"]
    spec = ChartSpec(key="ten", label="Ten levels", levels=[{"by": "category", "depth": d} for d in (1, 2, 3, 4)] + [
        {"by": "account"}, {"by": "month"}, {"by": "merchant"}, {"by": "group"}, {"by": "category"}, {"by": "category", "depth": 1}])
    assert len(spec.levels) == 10


@pytest.mark.parametrize(
    "chart, message",
    [
        ({"key": "x", "label": "X", "levels": []}, "at least 1"),
        ({"key": "x", "label": "X", "levels": [{"by": "month"}] * 11}, "at most 10"),
        ({"key": "x", "label": "X", "levels": [{"by": "dimension"}]}, "needs 'dimension'"),
        ({"key": "x", "label": "X", "levels": [{"by": "group", "depth": 1}]}, "'depth' only applies"),
        ({"key": "x", "label": "X", "range": "custom", "levels": [{"by": "month"}]}, "needs 'start' and 'end'"),
        ({"key": "x", "label": "X", "levels": [{"by": "month"}, {"by": "month"}]}, "at most one month level"),
        ({"key": "x", "label": "X", "levels": [{"by": "flow"}]}, "needs flow 'both'"),
        ({"key": "x", "label": "X", "levels": [{"by": "dimension", "dimension": "nope"}]}, "unknown dimension 'nope'"),
        ({"key": "x", "label": "X", "levels": [{"by": "month"}], "filters": {"categories": ["nope"]}}, "unknown category 'nope'"),
        ({"key": "x", "label": "X", "levels": [{"by": "month"}], "filters": {"dimension_values": {"division": ["west"]}}}, "unknown value 'west'"),
        ({"key": "deep", "label": "X", "levels": [{"by": "month"}]}, "duplicate chart key"),
    ],
)
def test_invalid_charts_are_rejected(chart, message):
    with pytest.raises(ValidationError, match=message):
        make(charts=BLUEPRINT["charts"] + [chart])


def test_templates_ship_with_charts_that_validate():
    for key in ("personal", "family", "freelancer", "small_business"):
        bp = build_template(key, "it")
        assert {"trend", "by_category", "category_tree", "by_account"} <= {c.key for c in bp.charts}
    assert "necessity" in {c.key for c in build_template("personal").charts}
    assert "for_whom" in {c.key for c in build_template("family").charts}


def test_the_diff_reports_charts():
    old = make()
    charts = [dict(c) for c in BLUEPRINT["charts"]]
    charts[0] = {**charts[0], "kind": "treemap"}
    new = make(charts=charts[:2] + [{"key": "new", "label": "N", "levels": [{"by": "account"}]}])
    diff = diff_blueprints(old, new)
    assert diff["charts"] == {"added": ["new"], "removed": ["groups"], "changed": ["deep"]}
    assert not diff["is_empty"]
    assert diff_blueprints(old, make())["is_empty"]


# ── ranges ───────────────────────────────────────────────────────────────────

def test_ranges_follow_the_calendar():
    today = datetime.date(2024, 3, 15)
    d = datetime.date
    assert chart_range("this_month", None, None, today) == (d(2024, 3, 1), d(2024, 3, 31))
    assert chart_range("last_month", None, None, today) == (d(2024, 2, 1), d(2024, 2, 29))
    assert chart_range("last_3_months", None, None, today) == (d(2024, 1, 1), d(2024, 3, 31))
    assert chart_range("last_12_months", None, None, today) == (d(2023, 4, 1), d(2024, 3, 31))
    assert chart_range("this_year", None, None, today) == (d(2024, 1, 1), d(2024, 12, 31))
    assert chart_range("last_year", None, None, today) == (d(2023, 1, 1), d(2023, 12, 31))
    assert chart_range("all", None, None, today, d(2022, 7, 9)) == (d(2022, 7, 1), d(2024, 3, 31))
    assert chart_range("custom", d(2024, 1, 10), d(2024, 2, 5), today) == (d(2024, 1, 10), d(2024, 2, 5))
    assert months_in(d(2024, 1, 1), d(2024, 3, 31)) == 3 and months_in(d(2024, 3, 10), d(2024, 3, 12)) == 1
    assert previous_range(d(2024, 1, 1), d(2024, 3, 31)) == (d(2023, 10, 1), d(2023, 12, 31))
    assert previous_range(d(2024, 3, 10), d(2024, 3, 19)) == (d(2024, 2, 29), d(2024, 3, 9))


# ── endpoint ─────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, headers, category, amount, date, description="x", **extra):
    r = client.post("/api/transactions", json={"amount": amount, "category": category, "description": description, "date": date, **extra}, headers=headers)
    assert r.status_code in (200, 201), r.text
    return r.json()


def by_key(nodes):
    return {n["key"]: n for n in nodes}


def test_a_chart_nests_amounts_level_by_level(client):
    ws = client.post("/api/workspaces", json={"name": "A", "blueprint": BLUEPRINT}).json()
    headers = {"X-Workspace-Id": str(ws["id"])}
    add(client, headers, "fuel", -60, "2024-03-05", "Q8 Milano")
    add(client, headers, "Carburante", -30, "2024-03-20", "ENI station")  # label resolves to the key
    add(client, headers, "tolls", -10, "2024-03-07")
    add(client, headers, "warehouse", -200, "2024-03-01")
    add(client, headers, "travel", -150, "2024-03-10")
    add(client, headers, "sconosciuta", -5, "2024-03-11")  # not in the blueprint
    add(client, headers, "revenue", 1000, "2024-03-27")
    add(client, headers, "fuel", -700, "2024-02-15")  # previous month
    transfer = add(client, headers, "fuel", -400, "2024-03-15")
    client.put(f"/api/transactions/{transfer['id']}", json={"is_transfer": True}, headers=headers)

    res = client.post("/api/reports/chart", json={"key": "deep"}, headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["kind"], body["start"], body["end"], body["months"]) == ("sunburst", "2024-03-01", "2024-03-31", 1)
    assert body["total"] == 455.0 and body["count"] == 6
    assert [lv["label"] for lv in body["levels"]] == ["Divisione", "Categoria", "Categoria"]
    divisions = by_key(body["children"])
    assert set(divisions) == {"north", "south", "_untagged"}
    north = divisions["north"]
    assert north["label"] == "Nord" and north["amount"] == 300.0 and north["share"] == round(300 / 455, 4)
    assert north["budget"] == 100.0 and north["budget_key"] == "north_budget"  # 1200 a year → 100 for one month
    assert north["value_key"] == "north" and north["value"] == north["amount"]  # the measure value is never shadowed
    areas = by_key(north["children"])
    assert set(areas) == {"logistics", "warehouse"}  # depth 2: warehouse is shallower and stays itself
    assert areas["logistics"]["amount"] == 100.0 and areas["logistics"]["parent_share"] == round(100 / 300, 4)
    leaves = by_key(areas["logistics"]["children"])
    assert leaves["fuel"]["amount"] == 90.0 and leaves["fuel"]["count"] == 2 and leaves["fuel"]["budget"] == 100.0
    assert leaves["tolls"]["amount"] == 10.0 and "budget" not in leaves["tolls"]
    assert leaves["fuel"]["coverage"] == 1.0  # manual entries count as confirmed
    unknown = divisions["_untagged"]
    assert unknown["amount"] == 5.0 and unknown["children"][0]["key"] == "?sconosciuta" and unknown["children"][0]["mapped"] is False
    assert any("scaled" in n for n in body["notes"])

    body = client.post("/api/reports/chart", json={"key": "trend"}, headers=headers).json()
    months = body["children"]
    assert [m["key"] for m in months] == ["2024-02", "2024-03"]  # months in calendar order
    march = by_key(months[1]["children"])
    assert march["expense"]["amount"] == 455.0 and march["income"]["amount"] == 1000.0
    assert months[0]["monthly_average"] == 350.0 and body["months"] == 2  # per month of the whole range

    body = client.post("/api/reports/chart", json={"key": "groups"}, headers=headers).json()
    groups = by_key(body["children"])
    assert groups["fixed"]["amount"] == 350.0 and groups["_ungrouped"]["amount"] == 105.0
    assert any("several groups" in n for n in body["notes"])


def test_ad_hoc_specs_filters_limits_merchants_and_previous_period(client):
    ws = client.post("/api/workspaces", json={"name": "A", "blueprint": BLUEPRINT}).json()
    headers = {"X-Workspace-Id": str(ws["id"])}
    for day, amount, desc in (("2024-03-02", -40, "Agip Milano 123"), ("2024-03-03", -25, "AGIP MILANO"), ("2024-03-04", -15, "ENI"), ("2024-03-05", -5, "Tamoil"), ("2024-02-10", -50, "Agip Milano")):
        add(client, headers, "fuel", amount, day, desc)
    add(client, headers, "travel", -300, "2024-03-10")

    spec = {"key": "adhoc", "label": "Top esercenti carburante", "levels": [{"by": "merchant", "limit": 2}],
            "range": "custom", "start": "2024-03-01", "end": "2024-03-31", "filters": {"categories": ["logistics"]},
            "compare": "previous_period", "measure": "count"}
    res = client.post("/api/reports/chart", json={"spec": spec}, headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total"] == 85.0  # travel is filtered out through the category subtree
    merchants = body["children"]
    assert [m["key"] for m in merchants] == ["agip milano", "eni", "_other"]
    assert merchants[0]["amount"] == 65.0 and merchants[0]["value"] == 2 and merchants[0]["previous"] == 50.0
    assert merchants[2]["folded"] == 1 and merchants[2]["amount"] == 5.0 and merchants[2]["previous"] == 0.0

    by_division = {**spec, "levels": [{"by": "dimension", "dimension": "division"}], "filters": {"dimension_values": {"division": ["south"]}}, "compare": "none"}
    body = client.post("/api/reports/chart", json={"spec": by_division}, headers=headers).json()
    assert [(c["key"], c["amount"]) for c in body["children"]] == [("south", 300.0)]

    assert client.post("/api/reports/chart", json={"key": "nope"}, headers=headers).status_code == 404
    assert client.post("/api/reports/chart", json={}, headers=headers).status_code == 400
    assert client.post("/api/reports/chart", json={"spec": {**spec, "levels": [{"by": "dimension", "dimension": "nope"}]}}, headers=headers).status_code in (400, 422)


def test_a_chart_on_a_removed_dimension_is_refused_at_save(client):
    ws = client.post("/api/workspaces", json={"name": "A", "blueprint": BLUEPRINT}).json()
    headers = {"X-Workspace-Id": str(ws["id"])}
    res = client.put(f"/api/workspaces/{ws['id']}/blueprint", json={**BLUEPRINT, "dimensions": []}, headers=headers)
    assert res.status_code == 422 and "unknown dimension 'division'" in res.text


# ── colours ──────────────────────────────────────────────────────────────────

def test_colours_are_hex_lowercased_and_reported_by_the_diff():
    bp = make(categories=[{**BLUEPRINT["categories"][0], "color": "#1A2B3C"}] + BLUEPRINT["categories"][1:])
    assert bp.categories[0].color == "#1a2b3c"
    spec = ChartSpec(key="c", label="C", levels=[{"by": "category"}], colors={"fuel": "#ABCDEF", "": "#000000"})
    assert spec.colors == {"fuel": "#abcdef"}  # an empty key is dropped
    with pytest.raises(ValidationError, match="hex colour"):
        make(categories=[{**BLUEPRINT["categories"][0], "color": "red"}] + BLUEPRINT["categories"][1:])
    with pytest.raises(ValidationError, match="hex colour"):
        ChartSpec(key="c", label="C", levels=[{"by": "category"}], colors={"fuel": "#abc"})
    diff = diff_blueprints(make(), bp)
    assert diff["categories"]["color_changed"] == ["ops"] and not diff["is_empty"]


def test_a_chart_part_takes_its_own_colour_then_the_category_s_then_none(client):
    categories = [{**BLUEPRINT["categories"][0], "color": "#112233"}] + BLUEPRINT["categories"][1:]
    charts = BLUEPRINT["charts"] + [{
        "key": "coloured", "label": "Colori", "kind": "bubble", "range": "custom", "start": "2024-03-01", "end": "2024-03-31",
        "levels": [{"by": "category", "depth": 1}, {"by": "category"}], "colors": {"tolls": "#ff0000", "sales_costs": "#00ff00"},
    }]
    ws = client.post("/api/workspaces", json={"name": "C", "blueprint": {**BLUEPRINT, "categories": categories, "charts": charts}}).json()
    headers = {"X-Workspace-Id": str(ws["id"])}
    add(client, headers, "fuel", -60, "2024-03-05")
    add(client, headers, "tolls", -10, "2024-03-07")
    add(client, headers, "travel", -150, "2024-03-10")
    body = client.post("/api/reports/chart", json={"key": "coloured"}, headers=headers).json()
    tops = by_key(body["children"])
    assert tops["ops"]["color"] == "#112233"  # the category's own colour
    leaves = by_key(tops["ops"]["children"])
    assert leaves["fuel"]["color"] == "#112233"  # inherited from the parent category
    assert leaves["tolls"]["color"] == "#ff0000"  # the chart's choice wins
    assert tops["sales_costs"]["color"] == "#00ff00"
    assert by_key(tops["sales_costs"]["children"])["travel"]["color"] is None  # nothing chosen: the palette decides
    # an ad-hoc spec colours any kind of part, an account here
    acc = client.post("/api/accounts", json={"name": "Conto", "account_type": "checking"}, headers=headers).json()
    add(client, headers, "fuel", -5, "2024-03-08", account_id=acc["id"])
    spec = {"key": "x", "label": "X", "range": "custom", "start": "2024-03-01", "end": "2024-03-31", "levels": [{"by": "account"}], "colors": {str(acc["id"]): "#0000ff"}}
    body = client.post("/api/reports/chart", json={"spec": spec}, headers=headers).json()
    assert by_key(body["children"])[str(acc["id"])]["color"] == "#0000ff"
