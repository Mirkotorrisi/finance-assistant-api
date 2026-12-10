"""Spending report routes."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.blueprint import ChartSpec
from src.routes.deps import resolve_workspace_id
from src.services.chart_service import ChartService
from src.services.spending_report_service import SpendingReportService

router = APIRouter(prefix="/api/reports", tags=["reports"])


def get_report_service(workspace_id: int = Depends(resolve_workspace_id)):
    from src.database.init import get_db_session

    session = get_db_session(workspace_id)
    try:
        yield SpendingReportService(session)
    finally:
        session.close()


@router.get("/spending", summary="Spending (or income) totals")
def spending_report(
    start_date: str,
    end_date: str,
    group_by: str = "category",
    flow: str = "expense",
    account_id: Optional[int] = None,
    service: SpendingReportService = Depends(get_report_service),
):
    """Totals grouped by category, blueprint group, account or month. Transfers between own accounts are excluded."""
    try:
        return service.report(start_date, end_date, group_by, flow, account_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/budgets", summary="The blueprint's budgets against the transactions")
def budget_status(
    month: Optional[str] = None,
    service: SpendingReportService = Depends(get_report_service),
):
    """Every budget of the project's blueprint measured over ``month`` (``YYYY-MM``, default the current month; a
    yearly budget over that month's calendar year): amount, spent, remaining, share of the period elapsed, status
    (expense: ok | warning | over; income target: behind | on_track | reached), pace and coverage."""
    try:
        return service.budgets(month)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class ChartRequest(BaseModel):
    """Run a saved chart (``key``) or an ad-hoc one (``spec``, a blueprint ChartSpec); nothing is stored."""

    key: Optional[str] = None
    spec: Optional[ChartSpec] = None


@router.post("/chart", summary="Run a chart")
def run_chart(body: ChartRequest, workspace_id: int = Depends(resolve_workspace_id)):
    """The tree of amounts a chart spec asks for: each node has ``amount``, ``share`` (of the total), ``parent_share``,
    ``monthly_average``, ``count``, ``coverage`` (confirmed share) and ``children`` for the next level; with
    ``compare: budget`` a node whose bucket has a budget carries ``budget`` (scaled to the period), with
    ``compare: previous_period`` every node carries ``previous``."""
    from src.database.init import get_db_session

    if (body.key is None) == (body.spec is None):
        raise HTTPException(status_code=400, detail="give exactly one of 'key' (a saved chart) or 'spec'")
    session = get_db_session(workspace_id)
    try:
        service = ChartService(session)
        try:
            return service.run_saved(body.key) if body.key is not None else service.run(body.spec)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"the blueprint has no chart {body.key!r}")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    finally:
        session.close()


@router.get("/category-usage", summary="Categories used by the transactions")
def category_usage(service: SpendingReportService = Depends(get_report_service)):
    """Each category name found in the data, how many transactions use it and which blueprint category it maps to
    (``key`` is null when the blueprint does not know it). Transfers are excluded."""
    return service.category_usage()
