"""Antigravity quota is not collected from third-party applications.

Google's Antigravity FAQ and Terms of Service do not support wrapping the
Antigravity CLI (``agy``) inside a third-party application on consumer plans.
Google's forum answer of 2026-11-23 extends that to read-only commands such as
``agy -p /usage``, so this adapter never starts ``agy``: not for a version
check, and not when the old ``antigravity-quota.enabled`` marker exists.

The provider stays registered so the Dashboard can show an Antigravity row
with a reason instead of a value. Users read the number in the official
Antigravity client.
"""

from __future__ import annotations

import time

from .base import QuotaSnapshot


# Short code; Dashboard maps it to a short English sentence. The fallback
# rendering (underscores replaced) is still meaningful for other consumers.
REASON = "consumer_quota_official_app_only"


class AntigravityQuotaProvider:
    provider_name = "antigravity"
    source_name = "not-collected"
    ttl_seconds = 180

    def read(self) -> QuotaSnapshot:
        return QuotaSnapshot(
            provider=self.provider_name,
            source=self.source_name,
            observed_at=int(time.time()),
            status="unavailable",
            reason=REASON,
        )
