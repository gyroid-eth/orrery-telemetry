"""Report on pytest selections without changing the required test plan."""

import hashlib
import json
import re
import sys
from html import escape
from pathlib import Path
from xml.etree import ElementTree

if __package__:
    from .ci_shard_files import discover_test_files
else:
    from ci_shard_files import discover_test_files


# A file-level hypothesis for observation only. Comments, fixtures and paths
# count as signals, but a platform branch in an imported helper can be missed.
OS_MARKER = re.compile(
    r"darwin|mac[ -]?os|macintosh|launchd|launchctl|fs[ _-]?events?|libproc|"
    r"sandbox-exec|osascript|apple[ _-]?(?:script|event)|/usr/bin/(?:security|sw_vers)|"
    r"xattr|\bACLs?\b|bash[ _-]?3[_.]?2|apfs|NFD|(?:sys|platform)\.platform|"
    r"platform\.(?:system|machine)\(|os\.uname|\buname\b|os\.name|systemd|"
    r"\blinux\b|/proc/|inotify|\bwsl2?\b|win32|\bwindows\b|/Applications/",
    re.IGNORECASE,
)


# Freeze the extra files before observing new runs. These were outside
# the reference heuristic but had previous failures or Linux skips.
EXTRA_MACOS_FILES = {
    "packages/agentstack_mail/tests/test_mail_p1_optimization.py",
    "packages/agentstack_mail/tests/test_mail_wake_param.py",
    "tests/test_codex_reservation_guard.py",
    "tests/test_dashboard_graph_poll_cost.py",
    "tests/test_dashboard_theme_bridge.py",
    "tests/test_dsh_logos.py",
    "tests/test_graph_mail_cache.py",
    "tests/test_mail_p2_health_watchdog.py",
    "tests/test_preregister_child_naming.py",
    "tests/test_reservation_conflict_http.py",
    "tests/test_resume_capability.py",
}


def macos_candidates(root: Path, files: set[str]) -> tuple[set[str], set[str], set[str]]:
    # A dependency may run on another shard. Inspect the same source set
    # everywhere, without importing test modules or following outside links.
    root = root.resolve()
    sources = {}
    for file in files | set(discover_test_files(root)):
        path = root / file
        if path.suffix == ".py" and path.is_file() and path.resolve().is_relative_to(root):
            sources[file] = path.read_text(encoding="utf-8", errors="replace")
    marked = {f for f, text in sources.items() if OS_MARKER.search(f + "\n" + text)}
    names = {Path(f).stem for f in marked}
    expanded = marked | (EXTRA_MACOS_FILES & sources.keys())
    for file in sources.keys() - expanded:
        imports = re.findall(r"(?:from|import)\s+([\w.]+)", sources[file])
        refs = {module.split(".")[-1] for module in imports}
        refs.update(re.findall(r"\btest_\w+(?=\.py)", sources[file]))
        if refs & names or Path(file).name.startswith(("test_fresh_", "test_spawn_child_", "test_codex_hook_")):
            expanded.add(file)
    return set(sources), marked, expanded


def read_report(path: Path) -> tuple[dict[tuple[str, str, str], bool], float]:
    root = ElementTree.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    results = {}
    recorded_case = False
    seconds = 0.0
    for suite in suites:
        seconds += float(suite.attrib["time"])
        for case in suite.findall("testcase"):
            recorded_case = True
            failed = case.find("failure") is not None or case.find("error") is not None
            if not failed and case.find("skipped") is not None:
                continue
            key = (case.get("file", ""), case.attrib["classname"], case.attrib["name"])
            results[key] = results.get(key, False) or failed
    if not recorded_case:
        raise ValueError("empty pytest report")
    return results, seconds


def summarize(selected: Path, full: Path) -> str:
    focused_cases, focused_time = read_report(selected)
    full_cases, full_time = read_report(full)
    missed = sum(failed and key not in focused_cases for key, failed in full_cases.items())
    differed = sum(failed and focused_cases.get(key) is False for key, failed in full_cases.items())
    selected_only = len(focused_cases.keys() - full_cases.keys())
    return "\n".join((
        "### macOS shadow comparison",
        "",
        "| Run | Cases | Errors or failures | Seconds |",
        "| --- | ---: | ---: | ---: |",
        f"| Selected | {len(focused_cases)} | {sum(focused_cases.values())} | {focused_time:.2f} |",
        f"| Full | {len(full_cases)} | {sum(full_cases.values())} | {full_time:.2f} |",
        "",
        f"- Full-run failures outside the selection: {missed}",
        f"- Full-run failures with a different selected result: {differed}",
        f"- Cases present only in the selected report: {selected_only}",
    ))


def macos_shadow(full: Path, root: Path = Path(".")) -> str:
    cases, _ = read_report(full)
    groups = {"OS marker": [], "No marker": [], "Unknown file": []}
    known, marked, expanded = macos_candidates(root, {key[0] for key in cases})
    outside = []
    for (file, classname, name), failed in cases.items():
        record = (failed, f"{file}::{classname}::{name}")
        if file not in known:
            groups["Unknown file"].append(record)
        elif file in marked:
            groups["OS marker"].append(record)
        else:
            groups["No marker"].append(record)
            if file not in expanded:
                outside.append(record)

    lines = ["### macOS file selection (observation only)", "",
             "| File category | Executed cases | Failures or errors |", "| --- | ---: | ---: |"]
    for group, results in groups.items():
        lines.append(f"| {group} | {len(results)} | {sum(failed for failed, _ in results)} |")
    for label, records in (("proposed", groups["No marker"]), ("expanded", outside)):
        missed = [key for failed, key in records if failed]
        lines.append(f"\nFull-run failures outside the {label} macOS selection: {len(missed)}")
        if missed:
            lines.extend(["", "<pre>", *map(escape, missed), "</pre>"])
    lines.append(f"\nExecuted cases outside the expanded macOS selection: {len(outside)}")
    return "\n".join(lines)


def public_results(full: Path) -> list[dict]:
    """Export only comparable identities, outcomes and elapsed seconds."""
    rows = []
    for case in ElementTree.parse(full).iter("testcase"):
        # Even a pytest parameter ID can contain local paths or fixture values.
        name = case.get("name", "")
        base = name.partition("[")[0]
        cls = case.get("classname", "")
        key = "\0".join((case.get("file", ""), cls, name))
        digest = hashlib.sha256(key.encode()).hexdigest()[:20]
        label = "case"
        if (re.fullmatch(r"(?:tests|integrations|packages)(?:\.[a-zA-Z_]\w*)*", cls)
                and re.fullmatch(r"test_\w+", base)):
            label = f"{cls}.{base}"
        duration = case.get("time", "0")
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", duration):
            raise ValueError("Invalid testcase duration")
        status = "passed"
        if case.find("failure") is not None or case.find("error") is not None:
            status = "failed"
        elif case.find("skipped") is not None:
            status = "skipped"
        rows.append({"name": f"{label}[{digest}]", "status": status, "seconds": float(duration)})
    if not rows:
        raise ValueError("Empty report")
    return rows


def main(selected: str, full: str) -> int:
    try:
        if selected == "--public-results":
            print(json.dumps(public_results(Path(full)), allow_nan=False))
        elif selected == "--macos-files":
            print(macos_shadow(Path(full)))
        else:
            print(summarize(Path(selected), Path(full)))
    except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        print(f"macOS shadow comparison unavailable ({type(error).__name__}).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
