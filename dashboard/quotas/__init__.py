"""Provider account quota telemetry for the dashboard."""

from __future__ import annotations

from .antigravity import AntigravityQuotaProvider
from .claude import ClaudeQuotaProvider
from .claude_account import ClaudeAccountQuotaProvider
from .claude_route import ClaudeQuotaRoute
from .codex import CodexQuotaProvider
from .codex_homes import codex_providers
from .service import QuotaService
from .deepseek import DeepSeekBalanceProvider
from .opencode_go import OpenCodeGoUsageProvider


def build_default_service(*, dsh_enabled=None) -> QuotaService:
    codex, error = codex_providers()
    return QuotaService(
        [
            ClaudeQuotaRoute(),
            *codex,
            AntigravityQuotaProvider(),
            *([DeepSeekBalanceProvider(dsh_enabled)] if dsh_enabled is not None else []),
            OpenCodeGoUsageProvider(),
        ],
        default_ttl_seconds=60,
        stale_seconds=600,
        codex_homes_error=error,
    )


__all__ = [
    "AntigravityQuotaProvider",
    "ClaudeAccountQuotaProvider",
    "ClaudeQuotaProvider",
    "ClaudeQuotaRoute",
    "CodexQuotaProvider",
    "QuotaService",
    "build_default_service",
]
