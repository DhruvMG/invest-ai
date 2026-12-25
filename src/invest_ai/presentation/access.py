"""The access code that unlocks ingesting new tickers and running research."""

from __future__ import annotations

import hmac

from pydantic import SecretStr


def access_code_ok(entered: str, configured: SecretStr | None) -> bool:
    """Constant-time comparison. With no code configured, nothing unlocks."""
    if configured is None or not configured.get_secret_value() or not entered:
        return False
    return hmac.compare_digest(
        entered.strip().encode("utf-8"), configured.get_secret_value().encode("utf-8")
    )
