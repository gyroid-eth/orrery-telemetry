"""Feature code must not branch on Demo. Only shared masking and external text may."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"

DEMO_CHECK_RE = re.compile(
    r"OrreryDemo(?!Worktrees\b)\w*|OrreryMobileDemo\b|data-demo(?:-sync)?(?![\w-])|dataset\??\.demo(?:Sync)?\b|"
    r"demoSync\b|\bdemo\s*\(\s*\)|\bmasked\s*[!=]==|\bmasker\s*\(|\btreeDemo\b"
)
JS_ONLY_RE = re.compile(r"\bwithheld\b")
BLOCK_COMMENT_RE = re.compile(r"^[ \t]*/\*.*?\*/", re.S | re.M)

# Shared Demo infrastructure or text that leaves the page (OS notifications, speech).
ALLOWLIST = {
    "dashboard/mobile/demo_sync.js": "shared page-wide controller",
    "dashboard/mobile/push.js": "OS notifications",
    "dashboard/mobile/push-sw.js": "background notifications",
    "dashboard/mobile/reader_voice.js": "speech output",
    "dashboard/mobile_push.py": "OS notifications",
    "dashboard/mobile/conversation_find.js": "project search ranges before clipping snippets",
    "dashboard/mobile/conversation_doc_comments.js": "compare detached revisions in the same masked coordinates",
    "dashboard/mobile/html_view.js": "reproject the sandboxed HTML document on mode changes",
    "dashboard/mobile/reader_reply_motion.js": "project words before splitting text for animation",
}

# Only these integration points in the large shell files can read Demo state.
SHELL_HOOKS = {
    "dashboard/mobile/read_aloud.js": (  # OS playback metadata, outside the page observer
        "const display=text=>window.OrreryDemo?.mask?.(text)??text;",
        "demo.observe(html,{attributes:true,attributeFilter:['data-demo','data-demo-sync']});",
    ),
    "dashboard/mobile/mobile.css": (  # whole-page sync gate and Demo badge
        'html[data-demo-sync="pending"]', 'html[data-demo-sync="failed"]',
        'html[data-demo="on"] .mobile-brand::after', 'html[data-demo="on"] :is(.phone-layout,.tablet-layout) .mobile-brand',
        'html[data-demo="on"] .reader-bar::after', 'html[data-demo="on"] .reader-fullscreen{',
        'html[data-demo=on] .tablet-layout .mobile-brand::after',
    ),
    "dashboard/mobile/mobile.js": (
        "const mask=window.OrreryDemo?.on||html.dataset.demo", "new MutationObserver(label).observe(html,",  # native picker
        "const demo=window.OrreryMobileDemo,state=", "if(!$('#home-settings').hidden&&",  # Settings
        "const b=prefs.querySelector('.pref-toggle'),state=", "}).observe(document.documentElement,{attributes:true,attributeFilter:['data-demo-sync']",
        "const demo=window.OrreryDemo,flags=", "if(['pending','failed'].includes(flags?.demoSync)",  # native confirm
    ),
    "dashboard/mobile/conversation.js": (
        "const masked=owner?.hasAttribute('data-demo-copy-masked')", "await navigator.clipboard.writeText(masked?",  # clipboard
        "const demo=window.OrreryDemo;",  # detached revision before highlighting
    ),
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
        source = path.read_text(errors="ignore")
        lines = source.splitlines()
        hits = [n for n in scan_text(source, suffix=path.suffix)
                if not lines[n-1].strip().startswith(SHELL_HOOKS.get(rel, ()))]
        if hits:
            results[rel] = hits
    return results


def test_no_new_feature_demo_checks():
    violations = []
    for rel, hits in sorted(scan_dashboard().items()):
        if rel in ALLOWLIST:
            continue
        violations.append(f"{rel}: lines {hits}")
    assert not violations, f"{MESSAGE}\n" + "\n".join(violations)
