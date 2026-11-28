"""Authentication: users, sessions (JWT in a cookie or bearer), invites and personal access tokens.

``FINANCE_AUTH_MODE=off`` (the development default) keeps the lightweight ``X-User-Id`` identity; ``on`` (forced in
production) requires a token on every request. Contract: docs/dev/piano-online.md.
"""
