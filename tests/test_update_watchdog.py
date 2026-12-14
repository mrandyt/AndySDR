"""14 Dec 2026: the update task ran but AndySDR.exe died as it started under it, nothing installed and AndySDR stayed
closed. A watchdog batch file starts AndySDR again and the next install asks Windows instead of using the task."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import updater as U


def test_script():
    s = U.task_watchdog_script(r"C:\Program Files\AndySDR\AndySDR.exe", r"C:\d\logs\update-task.log",
                               r"C:\d\updates\task_started.txt", r"C:\d\logs\updating.lock", r"C:\d\updates\task_failed.txt")
    assert s.startswith("@echo off\r\n") and s.endswith("\r\n")
    lines = s.split("\r\n")
    # phase 1: the task starts (mark) or the install is already running (lock); otherwise note it and restart
    assert 'if exist "C:\\d\\updates\\task_started.txt" goto started' in lines
    assert 'if exist "C:\\d\\logs\\updating.lock" goto running' in lines
    assert f"if %n% lss {U.WATCHDOG_WAIT_S // 5} goto wait" in lines
    assert any('> "C:\\d\\updates\\task_failed.txt"' in l for l in lines)
    # phase 3: waits for the install to finish (lock gone), then starts AndySDR if nothing has
    assert 'if not exist "C:\\d\\logs\\updating.lock" goto start' in lines
    i_start = lines.index(":start")
    assert any('start "" "C:\\Program Files\\AndySDR\\AndySDR.exe"' in l for l in lines[i_start:])
    assert lines.index(":running") < i_start and lines.index(":started") < lines.index(":running")
    assert "%TEMP%\\andysdr_wd.txt" in s and "\\\\" not in s
    s2 = U.task_watchdog_script("a.exe", "l", "m", "k", "f", "--server")
    assert 'start "" "a.exe" --server' in s2


def test_background_script_never_starts_andysdr():
    bg = U.update_script(["x.exe", "/SILENT"], r"C:\Program Files\AndySDR\AndySDR.exe", r"C:\d\logs\update-task.log",
                         "", interactive=False)
    tail = bg.split(":relaunch")[1]
    assert "explorer.exe" not in tail and 'start ""' not in tail and "updating.lock" in tail
    fg = U.update_script(["x.exe", "/SILENT"], r"C:\Program Files\AndySDR\AndySDR.exe", r"C:\d\logs\update-task.log")
    assert "explorer.exe" in fg.split(":relaunch")[1]


def test_flag_switches_off_task():
    d = tempfile.mkdtemp()
    os.environ["APPDATA"] = d
    os.environ["HOME"] = d
    real = U.data_dir
    U.data_dir = lambda: d
    try:
        os.makedirs(os.path.join(d, "updates"), exist_ok=True)
        open(os.path.join(d, "updates", U.TASK_FAILED), "w").write("x")
        up = U.Updater({}, lambda *a: None, lambda: None, mode="installer")
        assert up.task_failed and up.status()["task_failed"]
        assert not os.path.exists(os.path.join(d, "updates", U.TASK_FAILED))       # used once, then the task is tried again
        up2 = U.Updater({}, lambda *a: None, lambda: None, mode="installer")
        assert not up2.task_failed
    finally:
        U.data_dir = real


if __name__ == "__main__":
    test_script(); test_background_script_never_starts_andysdr(); test_flag_switches_off_task(); print("ok")
