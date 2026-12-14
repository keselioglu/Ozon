"""
Runs a .bat with no window at all (task #401: the H&M stock check every 30 minutes must never pop up over
the owner's work). Task Scheduler starts it with pythonw.exe (no console):

    pythonw.exe "<repo>\\hidden_launch.pyw" "<repo>\\run_hm_rolling_stock.bat" apply

It runs `cmd.exe /d /c <bat> [args]` in this folder with CREATE_NO_WINDOW (the .bat, its python and its
powershell date call share one invisible console) and exits with the .bat's exit code, so the task's Last
Run Result is the job's. Stdlib only; prints nothing (pythonw has no stdout). No .bat given -> exit 2.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def command(bat, args=()):
    """The command line run for `bat` (a path; a bare name is taken from this folder)."""
    path = bat if os.path.isabs(bat) else os.path.join(HERE, bat)
    return ["cmd.exe", "/d", "/c", path] + [str(a) for a in args]


def main(argv=None, call=subprocess.call):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return 2
    try:
        return call(command(argv[0], argv[1:]), cwd=HERE, creationflags=CREATE_NO_WINDOW)
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
