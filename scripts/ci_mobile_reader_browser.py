"""Run the required mobile and desktop browser cases and verify their JUnit results."""

from collections import Counter
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree


NODE_IDS = (
    "tests/test_mobile_reader_browser.py::test_bar_has_large_touch_targets_without_info_and_tabs_open_by_touch[phone1]",
    "tests/test_mobile_reader_browser.py::test_expanded_terminal_tail_fills_phone_and_retains_all_120_lines[Claude-phone0]",
    "tests/test_mobile_reader_browser.py::test_expanded_terminal_tail_fills_phone_and_retains_all_120_lines[Codex-phone0]",
    "tests/test_mobile_reader_browser.py::test_pending_send_cannot_change_pane_or_discard_its_receipt[commit-unknown]",
    "tests/test_mobile_reader_browser.py::test_only_a_reader_at_the_end_follows_a_growing_input_bar[end]",
    "tests/test_mobile_reader_browser.py::test_only_a_reader_at_the_end_follows_a_growing_input_bar[earlier]",
    "tests/test_mobile_reader_browser.py::test_tool_group_keyboard_keeps_position_open_state_and_nodes_on_poll",
    "tests/test_mobile_reader_close_focus.py::test_back_peels_file_preview_before_closing_graph_reader",
    "tests/test_mobile_reader_close_focus.py::test_closing_path_preview_returns_to_same_reader_and_scroll_position[back-True]",
    "tests/test_mobile_session_controls.py::test_phone_stages_permissions_and_confirms_once[True-phone0]",
    "tests/mobile_reader_browser.py::test_phone_approval_ready_renders_and_sends_choice",
    "tests/test_mobile_steer_browser.py::test_mobile_queue_unknown_leaves_no_commit_to_retry[phone0]",
    "tests/test_dashboard_help_map.py::test_network_controls_are_annotated_without_crossing",
    "tests/test_dashboard_mail_markdown.py::test_network_edge_mail_renders_document_on_expand",
    "tests/test_live_effort_harnesses.py::test_desktop_panel_explains_unselectable_effort",
)


def verify_report(report: Path) -> None:
    expected = Counter()
    for node_id in NODE_IDS:
        filename, name = node_id.split("::", 1)
        expected[filename.removesuffix(".py").replace("/", "."), name] += 1

    cases = list(ElementTree.parse(report).iter("testcase"))
    recorded = Counter((case.get("classname", ""), case.get("name", "")) for case in cases)
    if recorded != expected:
        raise ValueError(
            f"Required browser test IDs differ: missing {list((expected - recorded).elements())!r}, "
            f"unexpected {list((recorded - expected).elements())!r}"
        )
    for case in cases:
        for outcome in ("skipped", "failure", "error"):
            if case.find(outcome) is not None:
                raise ValueError(f"{case.attrib['classname']}::{case.attrib['name']} reported {outcome}")


if __name__ == "__main__":
    report = Path(sys.argv[1])
    result = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "-rs", f"--junitxml={report}", *NODE_IDS,
    ], check=False)
    if result.returncode:
        raise SystemExit(result.returncode)
    try:
        verify_report(report)
    except (OSError, ValueError, ElementTree.ParseError) as error:
        raise SystemExit(f"Required browser report rejected: {error}") from error
    print(f"Verified {len(NODE_IDS)} successful browser cases")
