"""
Windows Update restart policy (task #352, owner decision 2026-12-09; health check `windows-update-restart`).

2026-12-09 at 03:59 Windows Update restarted this PC ("Service pack (Planned)", then the 26H2 feature
update) and killed the 03:00 new-products run during the M&S walk: no new offers that day. The owner
chose "never restart while I'm logged on". The daily OzonSales_* jobs are Interactive, so they only run
while the owner is logged on: with this policy Windows Update never restarts the PC under them.

The policy is five REG_DWORD values under ONE key, HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate\\AU
(AU_KEY below; this script never reads or writes any other key, and never touches a service):
  NoAutoUpdate                  0   automatic updates stay on
  AUOptions                     4   auto download, scheduled install (NoAutoRebootWithLoggedOnUsers only
                                    takes effect together with AUOptions 4)
  ScheduledInstallDay           0   every day
  ScheduledInstallTime          12  12:00; with AUOptions 4 the default is 03:00, in the night jobs
  NoAutoRebootWithLoggedOnUsers 1   no automatic restart while a user is logged on
Updates still download and install; only the restart waits for the owner (Settings then says "Some
settings are managed by your organization").

  python windows_update_policy.py            same as --check
  python windows_update_policy.py --check    read-only, no admin needed. Exit 0 and the OK line when the
                                             policy is set; exit 1 with one PROBLEM: line per missing or
                                             wrong value and the fix (apply_windows_update_policy.bat)
  python windows_update_policy.py --apply    needs administrator (exit 2 and nothing written without it):
                                             writes ONLY the POLICY values under AU_KEY, prints each value
                                             before -> after, then runs the check

Not ok (`evaluate`): any POLICY value missing or different (NoAutoRebootWithLoggedOnUsers != 1 and
AUOptions != 4 are the ones that matter for restarts), or AlwaysAutoRebootAtScheduledTime == 1 (it forces
a restart at the scheduled time; --apply leaves it alone: delete it by hand).
The owner runs apply_windows_update_policy.bat as administrator once; agents must never run --apply or
the .bat (UAC prompt). Undo: delete the five values (or the AU key if nothing else is in it).
Reading and writing are injectable (`reader`, `writer`, `is_admin`) so the tests never touch the registry.
"""
import argparse
import sys

AU_KEY = r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU"   # under HKEY_LOCAL_MACHINE
AU_KEY_DISPLAY = "HKLM\\" + AU_KEY

POLICY = {
    "NoAutoUpdate": 0,
    "AUOptions": 4,
    "ScheduledInstallDay": 0,
    "ScheduledInstallTime": 12,
    "NoAutoRebootWithLoggedOnUsers": 1,
}
FORCED_RESTART_VALUE = "AlwaysAutoRebootAtScheduledTime"   # 1 = restart at the scheduled time anyway

OK_MESSAGE = "OK: Windows Update will not restart this PC while a user is logged on (policy set)"
FIX_MESSAGE = ("Windows may restart the PC during the 01:00-08:30 jobs (2026-12-09 03:59). "
               "Fix: right-click apply_windows_update_policy.bat -> Run as administrator, once.")
NOT_ADMIN_MESSAGE = ("Not running as administrator: nothing written. "
                     "Right-click apply_windows_update_policy.bat -> Run as administrator.")

WHY = {
    "NoAutoUpdate": "automatic updates on",
    "AUOptions": "auto download, scheduled install; needed for NoAutoRebootWithLoggedOnUsers",
    "ScheduledInstallDay": "every day",
    "ScheduledInstallTime": "installs at 12:00, not 03:00",
    "NoAutoRebootWithLoggedOnUsers": "no restart while logged on",
}

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (ValueError, OSError):
        pass


def _show(value):
    """A registry value for the log: ints as is, anything else (REG_SZ etc.) quoted."""
    if value is None:
        return "not set"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return repr(value)


def _is(value, expected):
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


def evaluate(values):
    """(ok, problems) for the values under AU_KEY ({name: value}; a missing name = not set). Pure, never
    raises. Not ok when a POLICY value is missing or different (NoAutoRebootWithLoggedOnUsers != 1,
    AUOptions != 4 included) or when AlwaysAutoRebootAtScheduledTime is 1."""
    if not isinstance(values, dict):
        values = {}
    problems = []
    for name, expected in POLICY.items():
        value = values.get(name)
        if _is(value, expected):
            continue
        state = "is not set" if value is None else f"is {_show(value)}"
        problems.append(f"{name} {state} (needs {expected}: {WHY[name]})")
    if _is(values.get(FORCED_RESTART_VALUE), 1):
        problems.append(f"{FORCED_RESTART_VALUE} is 1 (forces a restart at the scheduled install time; "
                        f"delete it or set it to 0)")
    return (not problems, problems)


# registry access (the only code that touches the registry; tests replace all three) --------------------

def read_registry(key_path):
    """{name: value} of every value under HKLM\\<key_path>; {} when the key doesn't exist. Read-only.
    Only AU_KEY is allowed."""
    if key_path != AU_KEY:
        raise ValueError(f"refusing to read {key_path!r}: only {AU_KEY_DISPLAY}")
    import winreg
    values = {}
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, AU_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
    except FileNotFoundError:
        return values
    with key:
        i = 0
        while True:
            try:
                name, value, _type = winreg.EnumValue(key, i)
            except OSError:
                break
            values[name] = value
            i += 1
    return values


def write_registry(key_path, name, value):
    """Set one REG_DWORD under HKLM\\<key_path> (creates the key when missing). Only AU_KEY and only the
    POLICY names/values are allowed; needs administrator."""
    if key_path != AU_KEY:
        raise ValueError(f"refusing to write {key_path!r}: only {AU_KEY_DISPLAY}")
    if name not in POLICY or POLICY[name] != value:
        raise ValueError(f"refusing to write {name}={value!r}: not in POLICY")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, AU_KEY, 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(value))


def running_as_admin():
    """True when this process is elevated (shell32.IsUserAnAdmin); False on any error or off Windows."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# check / apply -------------------------------------------------------------------------------------------

def _read(reader):
    """(values, error text or None); never raises."""
    try:
        values = reader(AU_KEY)
    except Exception as e:   # noqa: BLE001 - reported, not raised
        return {}, f"could not read {AU_KEY_DISPLAY}: {type(e).__name__}: {e}"
    return (values if isinstance(values, dict) else {}), None


def check(reader=None, out=print):
    """--check: read-only. Prints the result; returns the exit code (0 ok, 1 not ok)."""
    reader = reader or read_registry
    values, error = _read(reader)
    ok, problems = evaluate(values)
    if error:
        ok = False
        problems = [error] + problems
    if ok:
        out(OK_MESSAGE)
        return 0
    shown = ", ".join(f"{n} {_show(values.get(n))}" for n in list(POLICY) + [FORCED_RESTART_VALUE])
    out(f"{AU_KEY_DISPLAY}: {shown}")
    for p in problems:
        out(f"PROBLEM: {p}")
    out(FIX_MESSAGE)
    return 1


def apply(reader=None, writer=None, is_admin=None, out=print):
    """--apply: administrator only (exit 2, nothing written, otherwise). Writes ONLY the POLICY values
    under AU_KEY, prints each before -> after, then runs the check. Returns the exit code."""
    reader = reader or read_registry
    writer = writer or write_registry
    is_admin = is_admin or running_as_admin
    try:
        admin = bool(is_admin())
    except Exception:   # noqa: BLE001
        admin = False
    if not admin:
        out(NOT_ADMIN_MESSAGE)
        return 2
    before, error = _read(reader)
    if error:
        out(error)
    failed = []
    for name, value in POLICY.items():
        try:
            writer(AU_KEY, name, value)
        except Exception as e:   # noqa: BLE001 - reported, the check below shows the result
            failed.append(name)
            out(f"FAILED to write {name}: {type(e).__name__}: {e}")
    after, error = _read(reader)
    if error:
        out(error)
    out(f"{AU_KEY_DISPLAY}:")
    for name in POLICY:
        out(f"  {name}: {_show(before.get(name))} -> {_show(after.get(name))}")
    out("")
    rc = check(reader=reader, out=out)
    return max(rc, 1) if failed else rc


def main(argv=None, reader=None, writer=None, is_admin=None, out=print):
    ap = argparse.ArgumentParser(description="Windows Update must not restart this PC while a user is "
                                             "logged on (task #352). Default: --check (read-only).")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only check, no admin needed (default)")
    mode.add_argument("--apply", action="store_true",
                      help="write the policy (administrator only: use apply_windows_update_policy.bat)")
    args = ap.parse_args(argv)
    if args.apply:
        return apply(reader=reader, writer=writer, is_admin=is_admin, out=out)
    return check(reader=reader, out=out)


if __name__ == "__main__":
    sys.exit(main())
