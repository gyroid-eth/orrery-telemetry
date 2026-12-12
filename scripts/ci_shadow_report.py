"""Report on pytest selections without changing the required test plan."""

import re
import sys
from html import escape
from pathlib import Path
from xml.etree import ElementTree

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
    by_file = {}
    for (file, classname, name), failed in cases.items():
        if file not in by_file:
            path = root / file
            group = "Unknown file"
            if path.suffix == ".py" and path.is_file() and path.resolve().is_relative_to(root.resolve()):
                text = path.read_text(encoding="utf-8", errors="replace")
                group = "OS marker" if OS_MARKER.search(file + "\n" + text) else "No marker"
            by_file[file] = group
        groups[by_file[file]].append((failed, f"{file}::{classname}::{name}"))

    lines = ["### macOS file selection (observation only)", "",
             "| File category | Executed cases | Failures or errors |", "| --- | ---: | ---: |"]
    for group, results in groups.items():
        lines.append(f"| {group} | {len(results)} | {sum(failed for failed, _ in results)} |")
    missed = [key for failed, key in groups["No marker"] if failed]
    lines.append(f"\nFull-run failures outside the proposed macOS selection: {len(missed)}")
    if missed:
        lines.extend(["", "<pre>", *map(escape, missed), "</pre>"])
    return "\n".join(lines)


def main(selected: str, full: str) -> int:
    try:
        if selected == "--macos-files":
            print(macos_shadow(Path(full)))
        else:
            print(summarize(Path(selected), Path(full)))
    except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        print(f"macOS shadow comparison unavailable ({type(error).__name__}).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
