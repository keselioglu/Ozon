"""Task #397: run_content.bat (07:30, OzonSales_DailyContent, PT3H) runs the M&S part, then the H&M part, both
descriptions only, into the same log; its exit code is the first non-zero of the two; one "Finished with exit
code N" line (resume_cut_off_jobs.END_LINE_RE and the log-content check depend on it)."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import resume_cut_off_jobs as rc

ROOT = Path(__file__).resolve().parents[1]
BAT = (ROOT / "run_content.bat").read_text(encoding="utf-8")
CMDS = [ln.strip() for ln in BAT.splitlines() if ln.strip() and not ln.strip().upper().startswith(("REM", "@ECHO"))]

MS_CMD = "%PY% -u improve_content.py --only annotation --limit-offers 100 --max-minutes 100 >> %LOG% 2>&1"
HM_CMD = "%PY% -u improve_content_hm.py --only annotation --limit-offers 50 --max-minutes 50 >> %LOG% 2>&1"


def test_both_brands_run_in_order_into_the_same_log():
    assert MS_CMD in CMDS and HM_CMD in CMDS
    assert CMDS.index(MS_CMD) < CMDS.index(HM_CMD)
    assert "set LOG=content_daily_%D%.log" in CMDS
    assert sum(">> %LOG%" in c for c in CMDS if c.startswith("%PY%")) == 2
    assert [c for c in CMDS if c.startswith("%PY%")] == [MS_CMD, HM_CMD]


def test_limits_add_up_to_150_offers_within_the_3_hour_task_limit():
    offers = [int(m) for m in re.findall(r"--limit-offers (\d+)", BAT)]
    minutes = [float(m) for m in re.findall(r"--max-minutes (\d+)", BAT)]
    assert offers == [100, 50] and sum(offers) == 150
    assert minutes == [100, 50] and sum(minutes) < 180


def test_exit_code_is_the_first_non_zero_and_both_always_run():
    i_ms, i_hm = CMDS.index(MS_CMD), CMDS.index(HM_CMD)
    assert CMDS[i_ms + 1] == "set RC=%errorlevel%"
    assert CMDS[i_hm + 1] == "set RC_HM=%errorlevel%"
    assert CMDS[i_hm + 2] == 'if "%RC%"=="0" set RC=%RC_HM%'
    assert CMDS[-2:] == ["echo [%date% %time%] Finished with exit code %RC% >> %LOG%", "exit /b %RC%"]
    between = CMDS[i_ms + 1:i_hm]
    assert not any(c.lower().startswith(("exit", "goto", "if ")) for c in between)   # the H&M part always runs


FAKE_PART = """import os, sys
name = os.path.basename(sys.argv[0])
print(f"{name} {' '.join(sys.argv[1:])}")
sys.exit(int(os.environ["RC_MS" if name == "improve_content.py" else "RC_HM"]))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe")
@pytest.mark.parametrize("rc_ms, rc_hm, expected", [(0, 0, 0), (0, 2, 2), (2, 0, 2), (1, 2, 1), (2, 1, 2)])
def test_the_bat_runs_both_parts_and_exits_with_the_first_non_zero(tmp_path, rc_ms, rc_hm, expected):
    """A copy of the .bat in tmp_path with python and two fake parts (it cd's into its own folder)."""
    lines = BAT.splitlines()
    py_line = next(i for i, ln in enumerate(lines) if ln.startswith("set PY="))
    lines[py_line] = f'set PY="{sys.executable}"'
    crlf = chr(13) + chr(10)
    (tmp_path / "run_content.bat").write_text(crlf.join(lines) + crlf, encoding="utf-8", newline="")
    for name in ("improve_content.py", "improve_content_hm.py"):
        (tmp_path / name).write_text(FAKE_PART, encoding="utf-8")
    env = {**os.environ, "RC_MS": str(rc_ms), "RC_HM": str(rc_hm)}
    proc = subprocess.run(["cmd", "/c", str(tmp_path / "run_content.bat")], env=env, cwd=str(tmp_path),
                          capture_output=True, timeout=120)
    assert proc.returncode == expected
    logs = list(tmp_path.glob("content_daily_*.log"))
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8", errors="replace")
    body = [ln.strip() for ln in text.splitlines() if ln.strip()]
    assert "improve_content.py -u --only annotation --limit-offers 100 --max-minutes 100" not in text
    assert any(ln == "improve_content.py --only annotation --limit-offers 100 --max-minutes 100" for ln in body)
    assert any(ln == "improve_content_hm.py --only annotation --limit-offers 50 --max-minutes 50" for ln in body)
    assert "H&M max 50 offers - M&S part exit code " + str(rc_ms) in text
    assert rc.END_LINE_RE.match(body[-1]) and body[-1].endswith(f"Finished with exit code {expected}")
    assert sum("Finished with exit code" in ln for ln in body) == 1


def test_one_end_line_the_resume_helper_reads():
    finished = [c for c in CMDS if "Finished with exit code" in c]
    assert finished == ["echo [%date% %time%] Finished with exit code %RC% >> %LOG%"]
    # the line between the parts is not an end line (a run cut off in the H&M part is still resumed)
    middle = "[15/12/2026  8:41:07,55] Content development: descriptions, H&M max 50 offers - M&S part exit code 0"
    assert not rc.END_LINE_RE.match(middle)
    assert rc.END_LINE_RE.match("[15/12/2026  8:59:12,03] Finished with exit code 0 ")
    assert ("OzonSales_DailyContent", "content_daily_{date}.log") in rc.JOBS


def test_no_bare_ampersand_in_echo_lines():
    """A bare & in "M&S" / "H&M" splits a cmd line (run_price_update.bat lost its start line to it)."""
    for c in CMDS:
        if c.lower().startswith("echo"):
            assert re.search(r"(?<!\^)&", c.replace(">> %LOG%", "")) is None, c
