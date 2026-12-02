"""update_price_bat_comments.py: only the REM lines of run_price_update.bat change."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import update_price_bat_comments as mod

LIVE_BAT = "\n".join([
    "@echo off",
    "REM Daily 05:00 price update (Task Scheduler: OzonSales_DailyPriceUpdate).",
    "REM old comment",
    'cd /d "%~dp0"',
    "set PYTHONUTF8=1",
    "%PY% -u refresh_prices.py >> %LOG% 2>&1",
    "%PY% -u find_missing_costs.py >> %LOG% 2>&1",
    "%PY% -u daily_price_update.py --apply >> %LOG% 2>&1",
    "set RC=%errorlevel%",
    "%PY% -u archive_pending.py >> %LOG% 2>&1",
    "echo [%date% %time%] Finished with exit code %RC% >> %LOG%",
    ""])


def _write(tmp_path, text, newline="\n"):
    p = tmp_path / "run_price_update.bat"
    p.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return p


def test_only_comments_change_and_idempotent(tmp_path):
    for nl in ("\n", "\r\n"):
        p = _write(tmp_path, LIVE_BAT, nl)
        before = p.read_bytes().decode()
        assert mod.main(["--bat", str(p)]) == 0
        after = p.read_bytes().decode()
        assert mod.commands(after) == mod.commands(before)
        assert "REM old comment" not in after
        rem = [ln for ln in after.splitlines() if ln.lstrip().upper().startswith("REM")]
        assert any("--exclude-hm" in ln for ln in rem)
        assert any("H&M prices are pushed" in ln for ln in rem)
        assert any("including the start" in ln for ln in rem)       # H&M ladder start = M&S start
        assert not any("never backdated" in ln for ln in rem)
        assert not any("NOT pushed" in ln or "--include-hm" in ln for ln in rem)
        assert "%PY% -u daily_price_update.py --apply >> %LOG% 2>&1" in mod.commands(after)
        assert not any("--include-hm" in ln or "--exclude-hm" in ln for ln in mod.commands(after))
        assert (nl == "\r\n") == ("\r\n" in after)
        assert mod.main(["--bat", str(p)]) == 0
        assert p.read_bytes().decode() == after


def test_dry_run_and_foreign_file_untouched(tmp_path):
    p = _write(tmp_path, LIVE_BAT)
    assert mod.main(["--bat", str(p), "--dry-run"]) == 0
    assert p.read_bytes().decode() == LIVE_BAT
    q = _write(tmp_path, "@echo off\nREM x\necho hi\n")
    assert mod.main(["--bat", str(q)]) == 1
    assert q.read_bytes().decode() == "@echo off\nREM x\necho hi\n"
    assert mod.main(["--bat", str(tmp_path / "nope.bat")]) == 1
