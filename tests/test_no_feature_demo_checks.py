"""Ratchet test preventing feature code from inspecting Demo state directly."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"

DEMO_CHECK_RE = re.compile(
    r"OrreryDemo\b|OrreryMobileDemo\b|data-demo(?:-sync)?\b|dataset\.demo(?:Sync)?\b|"
    r"demoSync\b|\bdemo\s*\(\s*\)|\bmasked\s*[!=]==|\bmasker\s*\(|\btreeDemo\b"
)
JS_ONLY_RE = re.compile(r"\bwithheld\b")
BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)

# Shared Demo infrastructure or text that leaves the page (OS notifications, speech).
ALLOWLIST = frozenset({
    "dashboard/mobile/demo_sync.js",
    "dashboard/mobile/push.js",
    "dashboard/mobile/push-sw.js",
    "dashboard/mobile/read_aloud.js",
    "dashboard/mobile/reader_voice.js",
    "dashboard/mobile_push.py",
})

# Existing legacy counts (ratchet: default ceiling is 0; values may only decrease).
LEGACY_CEILINGS = {
    "dashboard/mobile/conversation.js": 3,
    "dashboard/mobile/conversation_doc_comments.js": 1,
    "dashboard/mobile/conversation_find.js": 1,
    "dashboard/mobile/conversation_markdown.js": 3,
    "dashboard/mobile/conversation_steps.js": 1,
    "dashboard/mobile/html_view.js": 1,
    "dashboard/mobile/machine_resources.js": 2,
    "dashboard/mobile/mobile.css": 16,
    "dashboard/mobile/mobile.js": 13,
    "dashboard/mobile/network_view.js": 4,
    "dashboard/mobile/pasted_image_sync.js": 15,
    "dashboard/mobile/reader_reply_motion.js": 3,
    "dashboard/mobile/session_controls.js": 1,
    "dashboard/mobile/spawn.js": 6,
    "dashboard/mobile/workspace.js": 2,
}

MESSAGE = "Demo は共通の部品が文字を隠す。機能は Demo を見ない"


def scan_text(text: str, *, suffix: str) -> list[int]:
    if suffix in {".js", ".css"}:
        text = BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if (suffix == ".py" and stripped.startswith("#")) or (
            suffix == ".js" and stripped.startswith("//")
        ):
            continue
        if DEMO_CHECK_RE.search(line) or (suffix in {".js", ".html"} and JS_ONLY_RE.search(line)):
            hits.append(lineno)
    return hits


def scan_dashboard(base: Path = DASHBOARD) -> dict[str, list[int]]:
    results = {}
    for path in sorted(base.rglob("*")):
        if path.is_dir() or "vendor" in path.parts or "demo" in path.parts:
            continue
        if path.suffix not in {".js", ".html", ".css", ".py"}:
            continue
        rel = path.relative_to(base.parent).as_posix()
        hits = scan_text(path.read_text(errors="ignore"), suffix=path.suffix)
        if hits:
            results[rel] = hits
    return results


def test_no_new_feature_demo_checks():
    violations = []
    for rel, hits in sorted(scan_dashboard().items()):
        if rel in ALLOWLIST:
            continue
        ceiling = LEGACY_CEILINGS.get(rel, 0)
        if len(hits) > ceiling:
            violations.append(f"{rel}: {len(hits)} > ceiling {ceiling} (lines {hits[:8]})")
    assert not violations, f"{MESSAGE}\n" + "\n".join(violations)
