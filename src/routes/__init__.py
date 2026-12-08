"""API route modules."""

from src.routes.accounts import router as accounts_router
from src.routes.amazon_orders import router as amazon_orders_router
from src.routes.auth import router as auth_router
from src.routes.blueprints import router as blueprints_router
from src.routes.chat_history import router as chat_history_router
from src.routes.documents import router as documents_router
from src.routes.financial_data import router as financial_data_router
from src.routes.financial_summary import router as financial_summary_router
from src.routes.health import router as health_router
from src.routes.imports import router as imports_router
from src.routes.merchant_rules import router as merchant_rules_router
from src.routes.net_worth import router as net_worth_router
from src.routes.profile import router as profile_router
from src.routes.banking import router as banking_router
from src.routes.portfolio import router as portfolio_router
from src.routes.review import router as review_router
from src.routes.reports import router as reports_router
from src.routes.investments import router as investments_router
from src.routes.transactions import router as transactions_router
from src.routes.user_preferences import router as user_preferences_router
from src.routes.workspaces import router as workspaces_router

__all__ = [
    "health_router",
    "auth_router",
    "transactions_router",
    "accounts_router",
    "financial_data_router",
    "financial_summary_router",
    "merchant_rules_router",
    "user_preferences_router",
    "workspaces_router",
    "imports_router",
    "reports_router",
    "investments_router",
    "blueprints_router",
    "review_router",
    "net_worth_router",
    "profile_router",
    "banking_router",
    "portfolio_router",
    "chat_history_router",
    "documents_router",
    "amazon_orders_router",
]
