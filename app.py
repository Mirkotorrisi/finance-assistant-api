"""FastAPI application entry point for the finance assistant."""

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi_mcp import FastApiMCP
import uvicorn

from src.models import (
    AccountBalanceResponse,
    AccountBreakdownDetailResponse,
    AccountBreakdownResponse,
    AccountCreate,
    AccountItem,
    AccountResponse,
    AccountUpdate,
    BalanceResponse,
    DistributionItem,
    FinancialDataResponse,
    MonthlyDataResponse,
    MonthlySummaryResponse,
    SpendingDistributionResponse,
    TopCategoryItem,
    TransactionCreate,
    TransactionResponse,
    TransactionUpdate,
    TypeBreakdownItem,
)
from src.routes import (
    accounts_router,
    auth_router,
    financial_data_router,
    financial_summary_router,
    health_router,
    merchant_rules_router,
    transactions_router,
    user_preferences_router,
    workspaces_router,
    imports_router,
    reports_router,
    investments_router,
    blueprints_router,
    review_router,
    net_worth_router,
    profile_router,
    banking_router,
    portfolio_router,
    chat_history_router,
    documents_router,
    amazon_orders_router,
)
from src.auth.config import allowed_origins, validate_at_startup
from src.auth.middleware import AuthMiddleware
from src.database.init import close_database, init_database
from src.market.scheduler import scheduler as price_scheduler
from src.single_process import assert_single_process

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO line prints full URLs, API keys included
logger = logging.getLogger(__name__)


def cors_origins() -> list:
    """Browser origins allowed to call this service (``src.auth.config.allowed_origins``: ``FINANCE_CORS_ORIGINS`` else
    the UI's URL, never ``*``). The same list is the CSRF allow-list for cookie-authenticated writes."""
    return allowed_origins()


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    """Lifecycle events for the FastAPI application."""
    assert_single_process("finance-assistant-api")  # the price scheduler must run once, not once per worker
    validate_at_startup()  # FINANCE_AUTH_MODE / FINANCE_AUTH_SECRET: fail fast on a misconfiguration
    logger.info("Initializing database...")
    init_database()
    price_scheduler.start()  # no-op without ALPHAVANTAGE_API_KEY or with FINANCE_PRICES=off
    yield
    await price_scheduler.stop()
    logger.info("Closing database...")
    close_database()


tags_metadata = [
    {
        "name": "health",
        "description": "Health check endpoint to verify the API is running.",
    },
    {
        "name": "transactions",
        "description": (
            "CRUD operations for financial transactions. "
            "Positive amounts represent income; negative amounts represent expenses."
        ),
    },
    {
        "name": "accounts",
        "description": (
            "CRUD operations for financial accounts such as checking, savings, "
            "investment, or retirement accounts."
        ),
    },
    {
        "name": "financial-data",
        "description": "Aggregated yearly financial data including net worth, savings, and monthly breakdowns.",
    },
    {
        "name": "financial-summary",
        "description": (
            "High-level aggregation endpoints used by UI components: monthly summaries, "
            "spending distribution, and account breakdowns."
        ),
    },
    {
        "name": "merchant-rules",
        "description": (
            "Merchant alias rules: map description patterns to a fixed category. "
            "Used to override LLM categorization for known merchants."
        ),
    },
    {
        "name": "preferences",
        "description": (
            "Per-user onboarding preferences: focus categories, custom categories, "
            "budget target. Keyed by a lightweight client-generated user_id (no auth system yet)."
        ),
    },
]

app = FastAPI(
    title="Finance Assistant API",
    description=(
        "A personal finance management API that provides CRUD operations for transactions "
        "and accounts, plus aggregated views such as monthly summaries, spending distribution, "
        "and account breakdowns.\n\n"
        "## Features\n"
        "- **Transactions** – create, read, update, and delete financial transactions\n"
        "- **Accounts** – manage checking, savings, investment, and retirement accounts\n"
        "- **Financial Data** – yearly aggregated net-worth and savings data\n"
        "- **Financial Summary** – monthly summaries, spending distribution, and account breakdown\n\n"
        "Interactive documentation is available at `/docs` (Swagger UI) and `/redoc` (ReDoc)."
    ),
    version="2.0.0",
    contact={
        "name": "Finance Assistant",
        "url": "https://github.com/Mirkotorrisi/finance-assistant-api",
    },
    license_info={
        "name": "MIT",
    },
    openapi_tags=tags_metadata,
    lifespan=lifespan,
)

# Identity (bearer / session cookie / legacy X-User-Id) is resolved here, once per request; CORS stays outermost so
# preflights never reach the auth check.
app.add_middleware(AuthMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=False,  # the UI proxies same-origin; identity travels in a same-site cookie or a bearer header
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(transactions_router)
app.include_router(accounts_router)
app.include_router(financial_data_router)
app.include_router(financial_summary_router)
app.include_router(merchant_rules_router)
app.include_router(user_preferences_router)
app.include_router(workspaces_router)
app.include_router(imports_router)
app.include_router(reports_router)
app.include_router(investments_router)
app.include_router(blueprints_router)
app.include_router(review_router)
app.include_router(net_worth_router)
app.include_router(profile_router)
app.include_router(banking_router)
app.include_router(portfolio_router)
app.include_router(chat_history_router)
app.include_router(documents_router)
app.include_router(amazon_orders_router)

# The auto-generated MCP inlines every schema reference and cannot cope with the blueprint's recursive schema,
# so it is built on a twin app without the workspace routes (agents use finance-mcp for those) and mounted here.
mcp_api = FastAPI(title=app.title, version=app.version)
for _router in (
    health_router,
    transactions_router,
    accounts_router,
    financial_data_router,
    financial_summary_router,
    merchant_rules_router,
    user_preferences_router,
    imports_router,
    reports_router,
    investments_router,
    review_router,
    net_worth_router,
):
    mcp_api.include_router(_router)
mcp = FastApiMCP(mcp_api, headers=["authorization", "x-workspace-id", "x-user-id"])
mcp.mount_sse(app)

__all__ = [
    "app",
    "TransactionCreate",
    "TransactionUpdate",
    "TransactionResponse",
    "BalanceResponse",
    "AccountCreate",
    "AccountUpdate",
    "AccountResponse",
    "AccountBalanceResponse",
    "MonthlyDataResponse",
    "AccountBreakdownResponse",
    "FinancialDataResponse",
    "TopCategoryItem",
    "MonthlySummaryResponse",
    "DistributionItem",
    "SpendingDistributionResponse",
    "TypeBreakdownItem",
    "AccountItem",
    "AccountBreakdownDetailResponse",
]


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=int(os.getenv("PORT", "8080")))

