"""Prepare legacy Mail search queries for SQLite FTS5 and LIKE."""
# Derived from the frozen MCP Agent Mail live baseline.
# See NOTICE.md, UPSTREAM_LICENSE, and AGENTSTACK_LICENSE for provenance and terms.

from __future__ import annotations

import re


# Patterns that are unsearchable in FTS5 - return None to signal "no results"
_FTS5_UNSEARCHABLE_PATTERNS = frozenset({"*", "**", "***", ".", "..", "...", "?", "??", "???", ""})
_LIKE_FALLBACK_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}")
_LIKE_FALLBACK_STOPWORDS = frozenset({"AND", "OR", "NOT", "NEAR"})

# Regex to detect hyphenated tokens that need quoting for FTS5
# Matches: POL-358, FEAT-123, foo-bar-baz, A-1
# Does not match: already-in-quotes, has spaces, etc.
_FTS5_HYPHENATED_TOKEN_RE = re.compile(r"(?<!\")([A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)(?!\")")


def _quote_hyphenated_tokens(query: str) -> str:
    """Quote hyphenated tokens in an FTS5 query to treat hyphens as literals.

    FTS5 interprets hyphens as syntax operators. This function detects
    hyphenated tokens (like POL-358, FEAT-123) that are not already quoted
    and wraps them in double quotes for literal matching.

    Parameters
    ----------
    query : str
        The FTS5 query string.

    Returns
    -------
    str
        The query with hyphenated tokens quoted.

    Examples
    --------
    >>> _quote_hyphenated_tokens("POL-358")
    '"POL-358"'
    >>> _quote_hyphenated_tokens("search for FEAT-123 and bd-42")
    'search for "FEAT-123" and "bd-42"'
    >>> _quote_hyphenated_tokens('"already-quoted"')
    '"already-quoted"'
    """
    if not query or "-" not in query:
        return query

    # Don't modify queries that are entirely within quotes
    if query.startswith('"') and query.endswith('"') and query.count('"') == 2:
        return query

    # Replace unquoted hyphenated tokens with quoted versions
    return _FTS5_HYPHENATED_TOKEN_RE.sub(r'"\1"', query)


_LIKE_ESCAPE_CHAR = "!"


def _like_escape(term: str) -> str:
    """Escape LIKE wildcards for literal substring matching."""
    return term.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _extract_like_terms(query: str, *, max_terms: int = 5) -> list[str]:
    """Extract LIKE fallback terms from a raw search query."""
    if not query:
        return []
    terms: list[str] = []
    for token in _LIKE_FALLBACK_TOKEN_RE.findall(query):
        if len(token) < 2:
            continue
        if token.upper() in _LIKE_FALLBACK_STOPWORDS:
            continue
        if token not in terms:
            terms.append(token)
        if len(terms) >= max_terms:
            break
    return terms


def _sanitize_fts_query(query: str) -> str | None:
    """Sanitize an FTS5 query string, fixing common issues where possible.

    SQLite FTS5 has specific syntax requirements. This function attempts to
    fix common mistakes rather than throwing errors. Returns None when the
    query cannot produce meaningful results (caller should return empty list).

    Fixes applied:
    - Strips whitespace
    - Removes leading bare `*` (keeps `term*` prefix patterns)
    - Converts unsearchable patterns to None (empty results)
    - Quotes hyphenated tokens (e.g., POL-358 → "POL-358") to prevent FTS5
      from interpreting the hyphen as a syntax operator

    Parameters
    ----------
    query : str
        The FTS5 query string to sanitize.

    Returns
    -------
    str | None
        The sanitized query string, or None if the query cannot produce results.
        When None is returned, the caller should return an empty result list
        instead of executing the query.
    """
    if not query:
        return None

    trimmed = query.strip()

    if not trimmed:
        return None

    # Check for bare patterns that can't match anything meaningful in FTS5
    if trimmed in _FTS5_UNSEARCHABLE_PATTERNS:
        return None

    # Bare boolean operators without terms - can't search
    upper_trimmed = trimmed.upper()
    if upper_trimmed in {"AND", "OR", "NOT"}:
        return None

    # FTS5 doesn't support leading wildcards (*foo), only trailing (foo*).
    # Strip leading "*" regardless of what follows: "*foo" -> "foo", "* bar" -> "bar"
    if trimmed.startswith("*"):
        if len(trimmed) == 1:
            return None
        # Strip leading "*" (and any following whitespace) and recurse
        return _sanitize_fts_query(trimmed[1:].lstrip())

    # Fix trailing lone asterisks that aren't part of prefix patterns
    # e.g., "foo *" -> "foo"
    if trimmed.endswith(" *"):
        trimmed = trimmed[:-2].rstrip()
        if not trimmed:
            return None

    # Multiple consecutive spaces -> single space
    trimmed = re.sub(r" {2,}", " ", trimmed)

    # Quote hyphenated tokens to prevent FTS5 from interpreting hyphens as operators
    # e.g., "POL-358" would otherwise fail with "no such column: 358"
    trimmed = _quote_hyphenated_tokens(trimmed)

    return trimmed if trimmed else None
