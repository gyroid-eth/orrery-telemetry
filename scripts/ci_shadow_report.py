"""Compare selected and full pytest reports from the same runner."""

import sys
from pathlib import Path
from xml.etree import ElementTree


def read_report(path: Path) -> tuple[dict[tuple[str, str, str], bool], float]:
    root = ElementTree.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    results = {}
    seconds = 0.0
    for suite in suites:
        seconds += float(suite.attrib["time"])
        for case in suite.findall("testcase"):
            key = (case.get("file", ""), case.attrib["classname"], case.attrib["name"])
            failed = case.find("failure") is not None or case.find("error") is not None
            results[key] = results.get(key, False) or failed
    if not results:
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


def main(selected: str, full: str) -> int:
    try:
        print(summarize(Path(selected), Path(full)))
    except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        print(f"macOS shadow comparison unavailable ({type(error).__name__}).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
