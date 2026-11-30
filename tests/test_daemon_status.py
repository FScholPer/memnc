"""daemon_status passes unit names to systemctl: only plain unit names get through."""

from __future__ import annotations

import pytest

from memnc.mcp import tools_monitor


class _Proc:
    stdout = "active\n"
    stderr = ""


@pytest.fixture
def systemctl_calls(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        return _Proc()

    monkeypatch.setattr(tools_monitor.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("unit", ["--user", "-x", "--property=ExecStart", "a b", "x;y", ""])
def test_unit_name_that_could_be_read_as_an_option_is_refused(systemctl_calls, unit):
    result = tools_monitor.daemon_status(unit)
    assert systemctl_calls == []
    assert result[unit] == "error: invalid unit name"


def test_plain_unit_name_is_checked_after_a_separator(systemctl_calls):
    result = tools_monitor.daemon_status("memnc-backlog-driver.service")
    assert systemctl_calls == [
        ["systemctl", "--user", "is-active", "--", "memnc-backlog-driver.service"]
    ]
    assert result == {"memnc-backlog-driver.service": "active"}
