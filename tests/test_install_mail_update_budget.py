"""Run the slow outage budget rehearsals independently under pytest --dist loadfile."""

import pathlib
import sys

import pytest

from test_install_mail_update import Stack, _candidate, _first_install, _result_line


@pytest.mark.parametrize("budget", ["09", "0009"])
def test_a_budget_with_a_leading_zero_is_read_as_decimal(tmp_path, budget):
    """bash reads 09 as a bad octal number; an arithmetic error in a test is
    false, which once let auto switch over budget (#176 review)."""
    stack = Stack(tmp_path)
    _candidate(stack.service_root, "fixture-old")
    real = pathlib.Path(sys.executable).parent / "agentstack-mail"
    # Answers health after about 8 s offline, so the expected outage is 10 s or
    # more: over a nine-second budget.
    _candidate(stack.service_root, "fixture-slow",
               broken={"agentstack-mail": f"#!/bin/sh\nsleep 7\nexec {real} \"$@\"\n"})
    try:
        _first_install(stack)
        pid = stack.pid()
        run = stack.install("fixture-slow", "--mail", "auto",
                            extra={"AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET": budget})
        assert run.returncode == 0, run.stdout + run.stderr
        assert "value too great for base" not in run.stderr
        assert _result_line(run.stdout)["result"] == "refused", run.stdout
        assert _result_line(run.stdout)["reason"] == "outage_over_budget"
        assert f"over the {budget}s budget" in run.stderr
        assert stack.pid() == pid
        assert not (stack.service_root / "backups").exists()
    finally:
        stack.teardown()


@pytest.mark.parametrize("budget", ["8s", "-1", "99999", "1e3"])
def test_a_budget_that_is_not_a_small_decimal_refuses_before_stopping(tmp_path, budget):
    stack = Stack(tmp_path)
    _candidate(stack.service_root, "fixture-old")
    _candidate(stack.service_root, "fixture-new")
    try:
        _first_install(stack)
        pid = stack.pid()
        run = stack.install("fixture-new", "--mail", "auto",
                            extra={"AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET": budget})
        assert run.returncode == 0, run.stdout + run.stderr
        assert _result_line(run.stdout)["reason"] == "outage_over_budget"
        assert "is not a number of seconds" in run.stderr
        assert stack.pid() == pid
    finally:
        stack.teardown()
