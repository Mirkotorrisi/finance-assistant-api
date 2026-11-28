#!/bin/sh
# Container entry point: optional migration, then uvicorn on $PORT (default 8080).
set -e
cd /app
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  echo "Running database migrations (alembic upgrade head)..."
  python -c "from src.database.migrate import upgrade_database; from sqlalchemy import create_engine; from src.config.database import DatabaseConfig; upgrade_database(create_engine(DatabaseConfig.resolve_url()))"
fi
exec uvicorn app:app --host 0.0.0.0 --port "${PORT:-8080}"
