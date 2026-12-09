"""Offline tests for windows_update_policy.py (task #352, health check `windows-update-restart`).
Fake registry readers/writers only: no test reads or writes the real registry or needs administrator."""
import json
import re
from pathlib import Path

import pytest

import windows_update_policy as wup

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (ROOT / "windows_update_policy.py").read_text(encoding="utf-8")
BAT = (ROOT / "apply_windows_update_policy.bat").read_text(encoding="utf-8")

FULL = {"NoAutoUpdate": 0, "AUOptions": 4, "ScheduledInstallDay": 0, "ScheduledInstallTime": 12,
        "NoAutoRebootWithLoggedOnUsers": 1}


class FakeRegistry:
    """Reader + writer over a dict per key path; records every write."""

    def __init__(self, values=None):
        self.keys = {wup.AU_KEY: dict(values or {})}
        self.writes = []
        self.reads = []

    def reader(self, key_path):
        self.reads.append(key_path)
        return dict(self.keys.get(key_path, {}))

    def writer(self, key_path, name, value):
        self.writes.append((key_path, name, value))
        self.keys.setdefault(key_path, {})[name] = value


def _run(argv, **kw):
    lines = []
    rc = wup.main(argv, out=lambda s="": lines.append(str(s)), **kw)
    return rc, lines


# POLICY / evaluate ------------------------------------------------------------------------------------

def test_policy_values_and_key():
    assert wup.POLICY == FULL
    assert wup.AU_KEY == r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"
    assert wup.AU_KEY_DISPLAY == r"HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"


def test_evaluate_full_policy_ok():
    assert wup.evaluate(dict(FULL)) == (True, [])
    # unrelated values under the key don't matter; AlwaysAutoRebootAtScheduledTime 0 is fine
    assert wup.evaluate(dict(FULL, AUPowerManagement=1, AlwaysAutoRebootAtScheduledTime=0)) == (True, [])


@pytest.mark.parametrize("name", list(FULL))
def test_evaluate_missing_key_fails(name):
    values = dict(FULL)
    del values[name]
    ok, problems = wup.evaluate(values)
    assert ok is False
    assert problems == [p for p in problems if p.startswith(name)] and len(problems) == 1
    assert f"{name} is not set (needs {FULL[name]}" in problems[0]


def test_evaluate_empty_or_bad_input_fails():
    ok, problems = wup.evaluate({})
    assert ok is False and len(problems) == len(FULL)
    for bad in (None, [], "x"):
        assert wup.evaluate(bad)[0] is False


def test_evaluate_no_auto_reboot_zero_fails():
    ok, problems = wup.evaluate(dict(FULL, NoAutoRebootWithLoggedOnUsers=0))
    assert ok is False
    assert problems == ["NoAutoRebootWithLoggedOnUsers is 0 (needs 1: no restart while logged on)"]


def test_evaluate_auoptions_three_fails():
    ok, problems = wup.evaluate(dict(FULL, AUOptions=3))
    assert ok is False
    assert len(problems) == 1 and problems[0].startswith("AUOptions is 3 (needs 4")


def test_evaluate_always_auto_reboot_fails():
    ok, problems = wup.evaluate(dict(FULL, AlwaysAutoRebootAtScheduledTime=1))
    assert ok is False
    assert len(problems) == 1 and problems[0].startswith("AlwaysAutoRebootAtScheduledTime is 1")


def test_evaluate_wrong_type_fails():
    # a REG_SZ "1" is not the REG_DWORD 1 Windows reads
    ok, problems = wup.evaluate(dict(FULL, NoAutoRebootWithLoggedOnUsers="1"))
    assert ok is False and problems[0].startswith("NoAutoRebootWithLoggedOnUsers is '1'")


# --check ----------------------------------------------------------------------------------------------

def test_check_ok_exit_0():
    reg = FakeRegistry(FULL)
    rc, lines = _run(["--check"], reader=reg.reader)
    assert rc == 0
    assert lines == ["OK: Windows Update will not restart this PC while a user is logged on (policy set)"]
    assert reg.reads == [wup.AU_KEY] and reg.writes == []


def test_check_is_the_default():
    reg = FakeRegistry(FULL)
    assert _run([], reader=reg.reader)[0] == 0
    assert _run([], reader=FakeRegistry({}).reader)[0] == 1


def test_check_not_set_exit_1_with_instruction():
    reg = FakeRegistry({})
    rc, lines = _run(["--check"], reader=reg.reader)
    assert rc == 1
    assert lines[-1] == ("Windows may restart the PC during the 01:00-08:30 jobs (2026-12-09 03:59). "
                         "Fix: right-click apply_windows_update_policy.bat -> Run as administrator, once.")
    problems = [x for x in lines if x.startswith("PROBLEM: ")]
    assert len(problems) == len(FULL)
    for name in FULL:
        assert any(name in p for p in problems)
    assert reg.writes == []
    assert not any(x.startswith("OK:") for x in lines)


def test_check_lists_only_wrong_values():
    rc, lines = _run(["--check"], reader=FakeRegistry(dict(FULL, AUOptions=3,
                                                            AlwaysAutoRebootAtScheduledTime=1)).reader)
    assert rc == 1
    problems = [x for x in lines if x.startswith("PROBLEM: ")]
    assert len(problems) == 2
    assert problems[0].startswith("PROBLEM: AUOptions is 3")
    assert problems[1].startswith("PROBLEM: AlwaysAutoRebootAtScheduledTime is 1")
    assert lines[-1] == wup.FIX_MESSAGE


def test_check_reader_error_is_a_problem_not_a_crash():
    def broken(key_path):
        raise PermissionError("access denied")
    rc, lines = _run(["--check"], reader=broken)
    assert rc == 1
    assert any("could not read" in x and "PermissionError" in x for x in lines)
    assert lines[-1] == wup.FIX_MESSAGE


def test_check_never_asks_for_admin():
    def no_admin_call():
        raise AssertionError("--check must not check for administrator")
    rc, _ = _run(["--check"], reader=FakeRegistry(FULL).reader, is_admin=no_admin_call)
    assert rc == 0


# --apply ----------------------------------------------------------------------------------------------

def test_apply_non_admin_exits_2_and_writes_nothing():
    reg = FakeRegistry({})
    rc, lines = _run(["--apply"], reader=reg.reader, writer=reg.writer, is_admin=lambda: False)
    assert rc == 2
    assert reg.writes == []
    assert reg.keys == {wup.AU_KEY: {}}
    assert any("administrator" in x and "nothing written" in x for x in lines)


def test_apply_admin_check_error_counts_as_non_admin():
    reg = FakeRegistry({})

    def boom():
        raise OSError("no shell32")
    rc, _ = _run(["--apply"], reader=reg.reader, writer=reg.writer, is_admin=boom)
    assert rc == 2 and reg.writes == []


def test_apply_admin_writes_exactly_the_policy_under_au_key():
    reg = FakeRegistry({"AUOptions": 3, "SomethingElse": 7})
    rc, lines = _run(["--apply"], reader=reg.reader, writer=reg.writer, is_admin=lambda: True)
    assert rc == 0
    assert sorted(reg.writes) == sorted((wup.AU_KEY, n, v) for n, v in FULL.items())
    assert len(reg.writes) == 5
    assert {k for k, _, _ in reg.writes} == {wup.AU_KEY}
    assert set(reg.keys) == {wup.AU_KEY}                       # no other key created
    assert reg.keys[wup.AU_KEY]["SomethingElse"] == 7           # other values left alone
    # each value before -> after, then the check's OK line
    assert "  AUOptions: 3 -> 4" in lines
    assert "  NoAutoRebootWithLoggedOnUsers: not set -> 1" in lines
    assert "  ScheduledInstallTime: not set -> 12" in lines
    assert lines[-1] == wup.OK_MESSAGE


def test_apply_leaves_always_auto_reboot_alone_and_check_fails():
    reg = FakeRegistry({"AlwaysAutoRebootAtScheduledTime": 1})
    rc, lines = _run(["--apply"], reader=reg.reader, writer=reg.writer, is_admin=lambda: True)
    assert rc == 1
    assert len(reg.writes) == 5
    assert all(n in FULL for _, n, _ in reg.writes)
    assert reg.keys[wup.AU_KEY]["AlwaysAutoRebootAtScheduledTime"] == 1
    assert lines[-1] == wup.FIX_MESSAGE


def test_apply_write_failure_is_reported_and_exit_not_zero():
    reg = FakeRegistry({})

    def writer(key_path, name, value):
        if name == "AUOptions":
            raise PermissionError("denied")
        reg.writer(key_path, name, value)
    rc, lines = _run(["--apply"], reader=reg.reader, writer=writer, is_admin=lambda: True)
    assert rc == 1
    assert any(x.startswith("FAILED to write AUOptions") for x in lines)


def test_check_and_apply_are_exclusive():
    with pytest.raises(SystemExit):
        wup.main(["--check", "--apply"], reader=FakeRegistry(FULL).reader, out=lambda s="": None)


# the real registry functions refuse anything else (no registry access needed to test this) ----------

def test_real_reader_and_writer_refuse_other_keys_and_values():
    with pytest.raises(ValueError):
        wup.read_registry(r"SOFTWARE\Other")
    with pytest.raises(ValueError):
        wup.write_registry(r"SOFTWARE\Other", "AUOptions", 4)
    with pytest.raises(ValueError):
        wup.write_registry(wup.AU_KEY, "AlwaysAutoRebootAtScheduledTime", 0)
    with pytest.raises(ValueError):
        wup.write_registry(wup.AU_KEY, "AUOptions", 3)


# source ------------------------------------------------------------------------------------------------

def test_source_has_no_other_registry_path():
    text = SOURCE.replace("\\\\", "\\")
    paths = set(re.findall(r"SOFTWARE\\[A-Za-z0-9_\\]+", text, flags=re.IGNORECASE))
    assert paths == {r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"}
    for hive in ("HKEY_CURRENT_USER", "HKEY_USERS", "HKEY_CLASSES_ROOT", "HKEY_CURRENT_CONFIG", "HKCU",
                 "SYSTEM\\", "CurrentControlSet"):
        assert hive not in text, hive
    # nothing that deletes registry data or touches services / other processes
    for word in ("DeleteKey", "DeleteValue", "subprocess", "os.system", "sc.exe", "net stop", "wuauserv"):
        assert word not in SOURCE, word
    assert SOURCE.count("SetValueEx(") == 1


def test_bat_self_elevates_and_runs_apply():
    assert "powershell -NoProfile -Command Start-Process" in BAT
    assert "-Verb RunAs" in BAT
    assert "windows_update_policy.py --apply" in BAT
    assert re.search(r"^pause\s*$", BAT, flags=re.MULTILINE | re.IGNORECASE)
    # the elevated relaunch passes a marker, so a failed elevation check can't loop for ever
    assert "'elevated'" in BAT and '"%~1"=="elevated"' in BAT


# health_checks.json ----------------------------------------------------------------------------------

def test_health_check_entry():
    data = json.loads((ROOT / "health_checks.json").read_text(encoding="utf-8"))
    checks = data.get("checks", data) if isinstance(data, dict) else data
    ids = [c["id"] for c in checks]
    assert ids.count("windows-update-restart") == 1
    check = checks[ids.index("windows-update-restart")]
    assert check["name"] == "Windows Update can't restart the PC while logged on"
    assert check["run"] == "python windows_update_policy.py --check"
    assert check["timeout_s"] == 60
    assert not check.get("pre_merge")
    assert check.get("enabled", True) is not False
    assert check.get("kind", "command") == "command"
    assert "2026-12-09" in check["why"] and "03:59" in check["why"]
