"""Amazon orders read from the confirmation emails (the gateway's webhook posts them here).

The UI lists them on the Amazon page and lets the user link, unlink or ignore; the assistant reads them through
finance-mcp. Scoped to the current project like the rest of the data.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from src.models.amazon_orders import (
    AmazonOrderCreate,
    AmazonOrderUpdate,
    RematchRequest,
)
from src.routes.deps import resolve_workspace_id
from src.services.amazon_order_service import AmazonOrderError, AmazonOrderService

router = APIRouter(prefix="/api/amazon-orders", tags=["amazon-orders"])


def get_amazon_order_service(workspace_id: int = Depends(resolve_workspace_id)):
    from src.database.init import get_db_session

    session = get_db_session(workspace_id)
    try:
        yield AmazonOrderService(session)
    finally:
        session.close()


def _guard(call):
    try:
        return call()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except AmazonOrderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("", summary="The project's Amazon orders, newest first")
def list_orders(
    status: str | None = Query(default=None, pattern=r"^(matched|unmatched|ambiguous|ignored)$"),
    year: int | None = Query(default=None, ge=1990, le=2100),
    query: str | None = Query(default=None, max_length=200, description="Text to look for in products, order number, subject or summary"),
    ids: str | None = Query(default=None, max_length=2000, description="Comma-separated order ids"),
    transaction_id: int | None = Query(default=None),
    include_ignored: bool = Query(default=False, description="Also the emails that were not order confirmations"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    service: AmazonOrderService = Depends(get_amazon_order_service),
) -> list[dict[str, Any]]:
    id_list: list[int] | None = None
    if ids:
        try:
            id_list = [int(part) for part in ids.split(",") if part.strip()]
        except ValueError:
            raise HTTPException(status_code=422, detail="ids must be comma-separated integers")
    return service.list(
        status=status, year=year, query=query, ids=id_list, transaction_id=transaction_id,
        include_ignored=include_ignored, limit=limit, offset=offset,
    )


@router.get("/summary", summary="Counts per status and the matched total")
def order_summary(service: AmazonOrderService = Depends(get_amazon_order_service)) -> dict[str, Any]:
    return service.summary()


@router.get("/seen", summary="Which of these email message ids are already stored")
def seen_messages(
    message_ids: str = Query("", max_length=20_000, description="Comma-separated message ids"),
    order_numbers: str = Query("", max_length=20_000, description="Comma-separated order numbers"),
    service: AmazonOrderService = Depends(get_amazon_order_service),
) -> dict[str, Any]:
    ids = [part.strip() for part in message_ids.split(",") if part.strip()]
    numbers = [part.strip() for part in order_numbers.split(",") if part.strip()]
    return {"seen": service.seen_message_ids(ids), "orders": service.known_order_numbers(numbers)}


@router.post("", status_code=201, summary="Store an order read from an email and look for the movement that paid it")
def create_order(data: AmazonOrderCreate, service: AmazonOrderService = Depends(get_amazon_order_service)) -> dict[str, Any]:
    return _guard(lambda: service.create(data))


@router.post("/rematch", summary="Try again to find the movements of the pending orders")
def rematch_orders(
    body: RematchRequest | None = None, service: AmazonOrderService = Depends(get_amazon_order_service)
) -> dict[str, Any]:
    return service.rematch(body.order_ids if body else None)


@router.get("/{order_id}", summary="One order with its products, the linked movement and the candidates")
def get_order(
    order_id: int,
    include_text: bool = Query(default=False, description="Also the email's text"),
    service: AmazonOrderService = Depends(get_amazon_order_service),
) -> dict[str, Any]:
    return _guard(lambda: service.get(order_id, include_text=include_text))


@router.patch("/{order_id}", summary="Link or unlink a movement, ignore the order, fix the products' categories")
def update_order(
    order_id: int, data: AmazonOrderUpdate, service: AmazonOrderService = Depends(get_amazon_order_service)
) -> dict[str, Any]:
    return _guard(lambda: service.update(order_id, data))


@router.delete("/{order_id}", summary="Delete the order (the movement keeps its category)")
def delete_order(order_id: int, service: AmazonOrderService = Depends(get_amazon_order_service)) -> dict[str, Any]:
    _guard(lambda: service.delete(order_id))
    return {"deleted": order_id}
