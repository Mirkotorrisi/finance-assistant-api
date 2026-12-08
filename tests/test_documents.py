"""Documents: files kept in the database with the model's reading, grouped by free kinds, linked to transactions."""

import base64

import pytest
from app import app
from fastapi.testclient import TestClient

from src.models.documents import normalize_kind

BLUEPRINT = {"name": "Io", "categories": [{"key": "tasse", "label": "Tasse"}, {"key": "spesa", "label": "Spesa"}]}
PDF = b"%PDF-1.4 fake f24 content"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def project(client, user="u1"):
    ws = client.post("/api/workspaces", json={"name": "P", "blueprint": BLUEPRINT}, headers={"X-User-Id": user}).json()
    return {"X-Workspace-Id": str(ws["id"]), "X-User-Id": user}


def account(client, h):
    return client.post("/api/accounts", json={"name": "Conto", "account_type": "checking"}, headers=h).json()["id"]


def doc_payload(**over):
    base = {
        "filename": "f24-giugno.pdf",
        "content_type": "application/pdf",
        "content_base64": base64.b64encode(PDF).decode(),
        "kind": "F24",
        "title": "F24 IVA giugno 2026",
        "summary": "Versamento IVA del secondo trimestre.",
        "issuer": "Agenzia delle Entrate",
        "document_date": "2026-06-16",
        "due_date": "2026-06-16",
        "amount": 1240.0,
        "currency": "eur",
        "facts": [{"key": "codice_tributo", "label": "Codice tributo", "value": "6032"}],
        "tags": ["IVA", "iva", " Trimestre 2 "],
        "text": "F24 ... codice tributo 6032 ... importo 1.240,00",
        "confidence": 0.9,
    }
    base.update(over)
    return base


def test_kind_is_normalised_to_one_spelling():
    assert normalize_kind("F24") == "f24"
    assert normalize_kind("Busta paga") == "busta_paga"
    assert normalize_kind("  CU / 2025 ") == "cu_2025"
    assert normalize_kind("") == "other"


def test_create_stores_the_file_and_the_reading_and_links_the_paying_transaction(client):
    h = project(client)
    acc = account(client, h)
    client.post("/api/transactions", json={"date": "2026-06-17", "amount": -1240.0, "category": "tasse",
                                           "description": "F24 AGENZIA ENTRATE", "account_id": acc}, headers=h)
    client.post("/api/transactions", json={"date": "2026-06-17", "amount": -50.0, "category": "spesa",
                                           "description": "COOP", "account_id": acc}, headers=h)

    res = client.post("/api/documents", json=doc_payload(), headers=h)
    assert res.status_code == 201, res.text
    doc = res.json()
    assert doc["kind"] == "f24" and doc["currency"] == "EUR" and doc["duplicate"] is False
    assert doc["tags"] == ["iva", "trimestre 2"]
    assert doc["size"] == len(PDF) and doc["has_text"] is True and "text" not in doc
    assert len(doc["linked_transaction_ids"]) == 1

    linked = client.get(f"/api/documents/{doc['id']}/transactions", headers=h).json()
    assert [t["description"] for t in linked] == ["F24 AGENZIA ENTRATE"]

    full = client.get(f"/api/documents/{doc['id']}", params={"include_text": "true"}, headers=h).json()
    assert full["text"].startswith("F24 ...")

    file = client.get(f"/api/documents/{doc['id']}/file", headers=h)
    assert file.status_code == 200 and file.content == PDF
    assert file.headers["content-type"].startswith("application/pdf")
    assert 'filename="f24-giugno.pdf"' in file.headers["content-disposition"]


def test_the_same_file_twice_is_not_duplicated(client):
    h = project(client)
    first = client.post("/api/documents", json=doc_payload(), headers=h).json()
    again = client.post("/api/documents", json=doc_payload(title="Altro titolo"), headers=h).json()
    assert again["duplicate"] is True and again["id"] == first["id"] and again["title"] == first["title"]
    assert len(client.get("/api/documents", headers=h).json()) == 1


def test_kinds_are_the_dynamic_sections_and_filters_work(client):
    h = project(client)
    client.post("/api/documents", json=doc_payload(), headers=h)
    client.post("/api/documents", json=doc_payload(filename="f24-luglio.pdf", content_base64=base64.b64encode(b"%PDF other").decode(),
                                                    title="F24 IVA luglio", document_date="2026-07-16", amount=900), headers=h)
    client.post("/api/documents", json=doc_payload(filename="busta.pdf", content_base64=base64.b64encode(b"%PDF payslip").decode(),
                                                    kind="Busta paga", title="Busta paga maggio", document_date="2025-05-31",
                                                    amount=2100, tags=["stipendio"], text="cedolino netto 2.100"), headers=h)

    kinds = client.get("/api/documents/kinds", headers=h).json()
    assert [(k["kind"], k["count"]) for k in kinds] == [("f24", 2), ("busta_paga", 1)]
    assert kinds[0]["latest"] == "2026-07-16" and kinds[0]["amount"] == 2140.0

    assert [d["title"] for d in client.get("/api/documents", params={"kind": "F24"}, headers=h).json()] == ["F24 IVA luglio", "F24 IVA giugno 2026"]
    assert [d["title"] for d in client.get("/api/documents", params={"year": 2025}, headers=h).json()] == ["Busta paga maggio"]
    assert [d["title"] for d in client.get("/api/documents", params={"query": "cedolino"}, headers=h).json()] == ["Busta paga maggio"]
    assert [d["title"] for d in client.get("/api/documents", params={"tag": "stipendio"}, headers=h).json()] == ["Busta paga maggio"]
    ids = ",".join(str(d["id"]) for d in client.get("/api/documents", params={"kind": "f24"}, headers=h).json())
    assert len(client.get("/api/documents", params={"ids": ids}, headers=h).json()) == 2


def test_the_user_corrects_the_reading_and_it_counts_as_confirmed(client):
    h = project(client)
    acc = account(client, h)
    t = client.post("/api/transactions", json={"date": "2026-01-10", "amount": -99.0, "category": "spesa",
                                               "description": "X", "account_id": acc}, headers=h).json()
    doc = client.post("/api/documents", json=doc_payload(), headers=h).json()
    assert doc["analysis_source"] == "ai"

    res = client.patch(f"/api/documents/{doc['id']}", json={"kind": "Imposte", "tags": ["iva"], "due_date": None,
                                                              "facts": [{"key": "anno", "label": "Anno", "value": "2026"}]}, headers=h)
    assert res.status_code == 200, res.text
    updated = res.json()
    assert updated["kind"] == "imposte" and updated["due_date"] is None and updated["analysis_source"] == "user"
    assert updated["facts"] == [{"key": "anno", "label": "Anno", "value": "2026"}]
    assert updated["title"] == doc["title"]  # untouched fields stay

    linked = client.post(f"/api/documents/{doc['id']}/link", json={"transaction_ids": [t["id"], 99999]}, headers=h).json()
    assert linked["linked_transaction_ids"] == [t["id"]]  # unknown ids are dropped
    unlinked = client.post(f"/api/documents/{doc['id']}/unlink", json={"transaction_ids": [t["id"]]}, headers=h).json()
    assert unlinked["linked_transaction_ids"] == []

    assert client.delete(f"/api/documents/{doc['id']}", headers=h).json() == {"deleted": doc["id"]}
    assert client.get(f"/api/documents/{doc['id']}", headers=h).status_code == 404


def test_documents_are_scoped_to_their_project_and_deleted_with_it(client):
    h1, h2 = project(client, "u1"), project(client, "u2")
    doc = client.post("/api/documents", json=doc_payload(), headers=h1).json()
    assert client.get("/api/documents", headers=h2).json() == []
    assert client.get(f"/api/documents/{doc['id']}", headers=h2).status_code == 404
    assert client.get(f"/api/documents/{doc['id']}/file", headers=h2).status_code == 404

    res = client.delete(f"/api/workspaces/{h1['X-Workspace-Id']}", headers=h1)
    assert res.status_code in (200, 204), res.text


def test_bad_base64_and_missing_file_are_refused(client):
    h = project(client)
    assert client.post("/api/documents", json=doc_payload(content_base64="***"), headers=h).status_code == 422
    assert client.post("/api/documents", json=doc_payload(content_base64=""), headers=h).status_code == 422
