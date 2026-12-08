"""Documents: files the user gives the assistant for context (tax forms, payslips, policies, contracts...).

The gateway reads the file (text, model) and posts the result here with the bytes in base64; the UI lists, edits
and downloads; the assistant reads summaries, facts and text through finance-mcp. Everything is scoped to the
current project like the rest of the data.
"""

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from src.auth.service import Identity
from src.models.documents import DocumentCreate, DocumentUpdate, LinkRequest
from src.routes.deps import current_identity, resolve_workspace_id
from src.services.document_service import DocumentError, DocumentService

router = APIRouter(prefix="/api/documents", tags=["documents"])


def get_document_service(workspace_id: int = Depends(resolve_workspace_id)):
    from src.database.init import get_db_session

    session = get_db_session(workspace_id)
    try:
        yield DocumentService(session)
    finally:
        session.close()


@router.get("", summary="The project's documents, newest first")
def list_documents(
    kind: Optional[str] = Query(default=None, max_length=64),
    year: Optional[int] = Query(default=None, ge=1990, le=2100),
    tag: Optional[str] = Query(default=None, max_length=60),
    query: Optional[str] = Query(default=None, max_length=200, description="Text to look for in title, summary, issuer, file name or content"),
    ids: Optional[str] = Query(default=None, max_length=1000, description="Comma-separated document ids"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    service: DocumentService = Depends(get_document_service),
) -> List[dict[str, Any]]:
    id_list: Optional[List[int]] = None
    if ids:
        try:
            id_list = [int(part) for part in ids.split(",") if part.strip()]
        except ValueError:
            raise HTTPException(status_code=422, detail="ids must be comma-separated integers")
    return service.list(kind=kind, year=year, tag=tag, query=query, ids=id_list, limit=limit, offset=offset)


@router.get("/kinds", summary="The kinds of document present, with counts: the sections of the Documents page")
def list_kinds(service: DocumentService = Depends(get_document_service)) -> List[dict[str, Any]]:
    return service.kinds()


@router.post("", status_code=201, summary="Store a document with its reading (file in base64)")
def create_document(
    data: DocumentCreate,
    service: DocumentService = Depends(get_document_service),
    identity: Identity = Depends(current_identity),
) -> dict[str, Any]:
    try:
        return service.create(data, user_id=identity.user_id)
    except DocumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/{document_id}", summary="One document; include_text adds the extracted text")
def get_document(
    document_id: int,
    include_text: bool = Query(default=False),
    service: DocumentService = Depends(get_document_service),
) -> dict[str, Any]:
    try:
        return service.get(document_id, include_text=include_text)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/{document_id}/file", summary="Download the original file")
def download_document(document_id: int, service: DocumentService = Depends(get_document_service)) -> Response:
    try:
        row = service.file(document_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    safe_name = row.filename.replace('"', "").replace("\r", "").replace("\n", "")
    return Response(
        content=row.content,
        media_type=row.content_type or "application/octet-stream",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"', "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{document_id}/transactions", summary="The transactions linked to the document")
def linked_transactions(document_id: int, service: DocumentService = Depends(get_document_service)) -> List[dict[str, Any]]:
    try:
        return service.linked_transactions(document_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.patch("/{document_id}", summary="Correct the reading: kind, title, tags, facts, dates, amount, links")
def update_document(
    document_id: int, data: DocumentUpdate, service: DocumentService = Depends(get_document_service)
) -> dict[str, Any]:
    try:
        return service.update(document_id, data)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/{document_id}/link", summary="Link transactions to the document")
def link_transactions(
    document_id: int, data: LinkRequest, service: DocumentService = Depends(get_document_service)
) -> dict[str, Any]:
    try:
        return service.link(document_id, data.transaction_ids)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/{document_id}/unlink", summary="Unlink transactions from the document")
def unlink_transactions(
    document_id: int, data: LinkRequest, service: DocumentService = Depends(get_document_service)
) -> dict[str, Any]:
    try:
        return service.link(document_id, data.transaction_ids, unlink=True)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.delete("/{document_id}", summary="Delete the document and its file")
def delete_document(document_id: int, service: DocumentService = Depends(get_document_service)) -> dict[str, Any]:
    try:
        service.delete(document_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"deleted": document_id}
