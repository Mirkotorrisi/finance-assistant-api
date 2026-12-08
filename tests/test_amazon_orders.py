"""Amazon orders read from the confirmation emails: stored with their products, tied to the movement that paid
them, the movement takes the dominant product's category as a suggestion."""

import pytest
from fastapi.testclient import TestClient

from app import app
from src.services.amazon_order_service import dominant_category

BLUEPRINT = {
    "name": "Io",
    "categories": [
        {"key": "shopping", "label": "Shopping"},
        {"key": "bambini", "label": "Bambini"},
        {"key": "elettronica", "label": "Elettronica"},
        {"key": "casa", "label": "Casa"},
    ],
}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def project(client, user="u1"):
    ws = client.post("/api/workspaces", json={"name": "P", "blueprint": BLUEPRINT}, headers={"X-User-Id": user}).json()
    return {"X-Workspace-Id": str(ws["id"]), "X-User-Id": user}


def account(client, h):
    return client.post("/api/accounts", json={"name": "Carta", "account_type": "credit_card"}, headers=h).json()["id"]


def tx(client, h, acc, date, amount, description, category="shopping", reviewed=False):
    """A movement as a statement import leaves it (category suggested, unreviewed); ``reviewed`` makes it the
    user's own entry, which the orders never recategorise."""
    if reviewed:
        body = {"date": date, "amount": amount, "category": category, "description": description, "account_id": acc}
        res = client.post("/api/transactions", json=body, headers=h)
        assert res.status_code in (200, 201), res.text
        return res.json()
    row = {"date": date, "amount": amount, "description": description, "category": category, "category_source": "ai"}
    res = client.post("/api/imports", json={"account_id": acc, "transactions": [row]}, headers=h)
    assert res.status_code in (200, 201), res.text
    return res.json()["transactions"][0]


def get_tx(client, h, transaction_id):
    """The API lists transactions; there is no single-row GET."""
    return next(t for t in client.get("/api/transactions", headers=h).json() if t["id"] == transaction_id)


def order_payload(**over):
    base = {
        "order_number": "403-1234567-7654321",
        "order_date": "2026-11-20",
        "total": 54.9,
        "currency": "eur",
        "email_kind": "order_confirmation",
        "thread_id": "t1",
        "message_id": "m1",
        "subject": "Il tuo ordine Amazon.it n. 403-1234567-7654321",
        "sender": "ordine-aggiornamento@amazon.it",
        "received_at": "2026-11-20T10:15:00+01:00",
        "summary": "Pannolini e una lampadina.",
        "text": "Grazie per il tuo ordine ... Pannolini Pampers x2 ... Lampadina LED ...",
        "confidence": 0.9,
        "items": [
            {"name": "Pannolini Pampers Baby Dry", "quantity": 2, "unit_price": 19.95, "line_total": 39.9, "category": "bambini", "confidence": 0.95},
            {"name": "Lampadina LED E27", "quantity": 1, "unit_price": 15.0, "line_total": 15.0, "category": "casa", "confidence": 0.8},
        ],
    }
    base.update(over)
    return base


def test_dominant_category_weighs_the_lines():
    items = [
        {"category": "casa", "line_total": 15.0},
        {"category": "bambini", "line_total": 39.9},
        {"category": None, "line_total": 100.0},
    ]
    assert dominant_category(items) == "bambini"
    assert dominant_category([{"category": "x", "unit_price": 2.0, "quantity": 3}, {"category": "y", "unit_price": 5.0, "quantity": 1}]) == "x"
    assert dominant_category([]) is None


def test_an_order_is_stored_matched_and_the_movement_takes_the_dominant_category(client):
    h = project(client)
    acc = account(client, h)
    charge = tx(client, h, acc, "2026-11-22", -54.9, "AMAZON EU SARL MILANO")
    tx(client, h, acc, "2026-11-22", -54.9, "COOP LOMBARDIA")  # same amount, not Amazon: never a candidate
    tx(client, h, acc, "2026-11-01", -54.9, "AMZN Mktp IT")  # before the order: not a candidate

    res = client.post("/api/amazon-orders", json=order_payload(), headers=h)
    assert res.status_code == 201, res.text
    order = res.json()
    assert order["status"] == "matched" and order["transaction_id"] == charge["id"] and order["match_source"] == "auto"
    assert order["currency"] == "EUR" and order["category"] == "bambini" and order["created"] is True
    assert [i["name"] for i in order["items"]] == ["Pannolini Pampers Baby Dry", "Lampadina LED E27"]
    assert order["received_at"] == "2026-11-20T09:15:00"  # naive UTC, like every DateTime column
    assert order["has_text"] is True and "text" not in order
    assert order["transaction"]["id"] == charge["id"]

    moved = get_tx(client, h, charge['id'])
    assert moved["category"] == "bambini" and moved["category_source"] == "ai" and moved["reviewed"] is False
    assert moved["confidence"] == 0.95

    full = client.get(f"/api/amazon-orders/{order['id']}", params={"include_text": "true"}, headers=h).json()
    assert full["text"].startswith("Grazie per il tuo ordine")

    summary = client.get("/api/amazon-orders/summary", headers=h).json()
    assert summary["orders"] == 1 and summary["matched"] == 1 and summary["amount_matched"] == 54.9


def test_the_same_email_twice_is_a_duplicate_and_the_same_order_again_updates_it(client):
    h = project(client)
    first = client.post("/api/amazon-orders", json=order_payload(), headers=h).json()
    again = client.post("/api/amazon-orders", json=order_payload(), headers=h).json()
    assert again["duplicate"] is True and again["id"] == first["id"]
    assert client.get("/api/amazon-orders/seen", params={"message_ids": "m1,m9"}, headers=h).json() == {"seen": ["m1"], "orders": []}

    # a later email of the same order (another message id): one row, updated, not two
    later = client.post("/api/amazon-orders", json=order_payload(message_id="m2", summary="Aggiornato"), headers=h).json()
    assert later["id"] == first["id"] and later["created"] is False and later["summary"] == "Aggiornato"
    assert len(client.get("/api/amazon-orders", headers=h).json()) == 1


def test_a_shipping_email_is_kept_as_ignored_and_hidden_from_the_list(client):
    h = project(client)
    # a shipping notice quoting the number of a stored order is its own ignored row: the order is untouched
    order = client.post("/api/amazon-orders", json=order_payload(), headers=h).json()
    notice = client.post("/api/amazon-orders", json=order_payload(email_kind="shipping", message_id="m-ship", items=[]), headers=h).json()
    assert notice["id"] != order["id"] and notice["status"] == "ignored" and notice["order_number"] is None
    same = client.get(f"/api/amazon-orders/{order['id']}", headers=h).json()
    assert same["email_kind"] == "order_confirmation" and len(same["items"]) == 2 and same["status"] == "unmatched"
    res = client.post("/api/amazon-orders", json=order_payload(order_number=None, email_kind="shipping", message_id="m3", items=[]), headers=h)
    assert res.status_code == 201
    assert res.json()["status"] == "ignored"
    assert [o["id"] for o in client.get("/api/amazon-orders", headers=h).json()] == [order["id"]]
    assert len(client.get("/api/amazon-orders", params={"include_ignored": "true"}, headers=h).json()) == 3
    assert client.get("/api/amazon-orders/seen", params={"message_ids": "m3"}, headers=h).json()["seen"] == ["m3"]


def test_unmatched_orders_are_retried_after_an_import_and_ambiguous_ones_wait_for_the_user(client):
    h = project(client)
    acc = account(client, h)
    order = client.post("/api/amazon-orders", json=order_payload(), headers=h).json()
    assert order["status"] == "unmatched" and order["transaction_id"] is None

    imported = client.post("/api/imports", json={
        "account_id": acc,
        "transactions": [
            {"date": "2026-11-23", "amount": -54.9, "description": "AMAZON EU SARL", "category": "shopping"},
            {"date": "2026-11-23", "amount": -12.0, "description": "BAR", "category": "shopping"},
        ],
    }, headers=h)
    assert imported.status_code in (200, 201), imported.text
    assert imported.json()["amazon_orders_matched"] == 1
    assert client.get(f"/api/amazon-orders/{order['id']}", headers=h).json()["status"] == "matched"

    # two Amazon charges of the same total: ambiguous, the user picks
    a = tx(client, h, acc, "2026-11-25", -20.0, "AMAZON EU SARL")
    b = tx(client, h, acc, "2026-11-26", -20.0, "AMZN Mktp IT*2")
    second = client.post("/api/amazon-orders", json=order_payload(order_number="403-0000000-0000001", message_id="m4", total=20.0), headers=h).json()
    assert second["status"] == "ambiguous"
    rematch = client.post("/api/amazon-orders/rematch", headers=h).json()
    assert rematch == {"checked": 1, "matched": 0, "matched_ids": []}
    pending = client.get(f"/api/amazon-orders/{second['id']}", headers=h).json()
    assert pending["status"] == "ambiguous" and pending["candidate_transaction_ids"] == [a["id"], b["id"]]
    assert [c["id"] for c in pending["candidates"]] == [a["id"], b["id"]]

    linked = client.patch(f"/api/amazon-orders/{second['id']}", json={"transaction_id": b["id"]}, headers=h).json()
    assert linked["status"] == "matched" and linked["match_source"] == "user" and linked["candidates"] == []
    assert get_tx(client, h, b['id'])["category"] == "bambini"
    # a movement pays one order only
    clash = client.patch(f"/api/amazon-orders/{order['id']}", json={"transaction_id": b["id"]}, headers=h)
    assert clash.status_code == 409
    # unlink, then ignore
    unlinked = client.patch(f"/api/amazon-orders/{second['id']}", json={"transaction_id": None}, headers=h).json()
    assert unlinked["status"] == "unmatched" and unlinked["transaction_id"] is None
    assert client.patch(f"/api/amazon-orders/{second['id']}", json={"status": "ignored"}, headers=h).json()["status"] == "ignored"


def test_as_many_equal_orders_as_equal_charges_are_paired_by_date(client):
    h = project(client)
    acc = account(client, h)
    # two identical charges already in the bank, then the two confirmations arrive (the email backfill)
    a = tx(client, h, acc, "2026-11-03", -79.99, "AMAZON EU SARL")
    b = tx(client, h, acc, "2026-11-04", -79.99, "AMZN Mktp IT*2")
    first = client.post("/api/amazon-orders", json=order_payload(order_number="407-0000000-0000001", message_id="c1", total=79.99, order_date="2026-11-02"), headers=h).json()
    assert first["status"] == "ambiguous" and first["candidate_transaction_ids"] == [a["id"], b["id"]]
    second = client.post("/api/amazon-orders", json=order_payload(order_number="407-0000000-0000002", message_id="c2", total=79.99, order_date="2026-11-02"), headers=h).json()
    assert second["status"] == "matched" and second["transaction_id"] == b["id"]  # two orders, two charges: paired by date
    one = client.get(f"/api/amazon-orders/{first['id']}", headers=h).json()
    assert one["status"] == "matched" and one["transaction_id"] == a["id"] and one["match_source"] == "auto" and one["candidates"] == []
    assert client.get("/api/amazon-orders/summary", headers=h).json()["matched"] == 2
    # three charges for two orders: not decidable, both ambiguous
    for day in ("2026-11-11", "2026-11-12", "2026-11-13"):
        tx(client, h, acc, day, -15.0, "AMAZON EU SARL")
    third = client.post("/api/amazon-orders", json=order_payload(order_number="407-0000000-0000003", message_id="c3", total=15.0, order_date="2026-11-10"), headers=h).json()
    fourth = client.post("/api/amazon-orders", json=order_payload(order_number="407-0000000-0000004", message_id="c4", total=15.0, order_date="2026-11-10"), headers=h).json()
    assert third["status"] == "ambiguous" and fourth["status"] == "ambiguous"
    assert client.post("/api/amazon-orders/rematch", headers=h).json()["matched"] == 0


def test_a_confirmed_category_is_never_overwritten_and_user_fixes_count(client):
    h = project(client)
    acc = account(client, h)
    charge = tx(client, h, acc, "2026-11-21", -54.9, "AMAZON EU SARL", reviewed=True)  # the user's own entry
    assert get_tx(client, h, charge['id'])["reviewed"] is True
    order = client.post("/api/amazon-orders", json=order_payload(), headers=h).json()
    assert order["status"] == "matched"
    assert get_tx(client, h, charge['id'])["category"] == "shopping"

    lamp = next(i for i in order["items"] if i["name"].startswith("Lampadina"))
    fixed = client.patch(f"/api/amazon-orders/{order['id']}", json={"items": [{"id": lamp["id"], "category": "elettronica"}]}, headers=h).json()
    assert next(i for i in fixed["items"] if i["id"] == lamp["id"])["category_source"] == "user"
    assert fixed["category"] == "bambini"  # the nappies still weigh more


def test_filters_search_and_scoping(client):
    h1, h2 = project(client, "u1"), project(client, "u2")
    client.post("/api/amazon-orders", json=order_payload(), headers=h1)
    client.post("/api/amazon-orders", json=order_payload(order_number="403-2", message_id="m5", order_date="2025-03-01", items=[{"name": "Cuffie Bluetooth", "category": "elettronica"}]), headers=h1)
    assert [o["order_number"] for o in client.get("/api/amazon-orders", headers=h1).json()] == ["403-1234567-7654321", "403-2"]
    assert [o["order_number"] for o in client.get("/api/amazon-orders", params={"year": 2025}, headers=h1).json()] == ["403-2"]
    assert [o["order_number"] for o in client.get("/api/amazon-orders", params={"query": "cuffie"}, headers=h1).json()] == ["403-2"]
    assert [o["order_number"] for o in client.get("/api/amazon-orders", params={"query": "pampers"}, headers=h1).json()] == ["403-1234567-7654321"]
    assert client.get("/api/amazon-orders", params={"status": "unmatched"}, headers=h1).json() != []
    # the other project sees nothing, and cannot reach the order by id
    assert client.get("/api/amazon-orders", headers=h2).json() == []
    first_id = client.get("/api/amazon-orders", headers=h1).json()[0]["id"]
    assert client.get(f"/api/amazon-orders/{first_id}", headers=h2).status_code == 404
    assert client.delete(f"/api/amazon-orders/{first_id}", headers=h2).status_code == 404
    assert client.delete(f"/api/amazon-orders/{first_id}", headers=h1).json() == {"deleted": first_id}
    # deleting the workspace empties the tables
    ws = int(h1["X-Workspace-Id"])
    assert client.delete(f"/api/workspaces/{ws}", params={"force": "true"}, headers=h1).status_code in (200, 204)
