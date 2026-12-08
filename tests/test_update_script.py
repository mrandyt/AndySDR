"""The update task's batch file: real Windows quoting (no Python \\" escapes), installer first, AndySDR started after."""
from andysdr.updater import update_script


def test_script():
    exe = r"C:\Program Files\AndySDR\AndySDR.exe"
    s = update_script([r"C:\Program Files\AndySDR\_update\AndySDR-Setup.exe", "/SILENT"], exe,
                      r"C:\Users\sdr\AppData\Roaming\AndySDR\logs\update-task.log")
    assert '\\"' not in s
    lines = s.split("\r\n")
    inst = r'"C:\Program Files\AndySDR\_update\AndySDR-Setup.exe" /SILENT'
    assert lines[0] == "@echo off"
    # a hung AndySDR.exe is killed BEFORE the installer runs (7 Dec: it held its files and the install aborted, code 5)
    kill = lines.index("taskkill /F /IM AndySDR.exe > nul 2>&1")
    first = lines.index(inst)
    assert kill < first, "AndySDR must be closed before the installer runs"
    # the exit code is captured straight after the installer, and a failed install gets one more go
    assert lines[first + 1] == "set rc=%errorlevel%"
    assert 'if "%rc%"=="0" goto relaunch' in lines
    assert lines.count(inst) == 2, "a failed install should be retried once"
    assert lines.index(":relaunch") > len(lines) - 1 - lines[::-1].index(inst), "relaunch comes after the retry"
    assert r'explorer.exe "C:\Program Files\AndySDR\AndySDR.exe"' in lines
    assert any(l.startswith("findstr") and l.endswith(r'start "" "C:\Program Files\AndySDR\AndySDR.exe"') for l in lines)
    assert not any("| find" in l for l in lines), "no pipe into find: it never ended on Andy's PC (8 Dec)"
    s2 = update_script(["x.exe"], exe, "l.log", "--server")
    assert r'start "" "C:\Program Files\AndySDR\AndySDR.exe" --server' in s2


if __name__ == "__main__":
    test_script()
    print("ok")

# 2.0.7: a lock file while the installer runs, removed before AndySDR is relaunched; AndySDR will not start meanwhile
import os, tempfile as _tf
from andysdr import updater as _u
_s = _u.update_script(["C:\\\\x\\\\AndySDR-Setup.exe", "/SILENT"], "C:\\\\Program Files\\\\AndySDR\\\\AndySDR.exe", "C:\\\\d\\\\logs\\\\update-task.log")
_L = _s.split("\r\n")
_lk = [i for i, l in enumerate(_L) if "updating.lock" in l]
assert len(_lk) == 2 and _L[_lk[0]].startswith("echo") and _L[_lk[1]].startswith("del"), _lk
assert _lk[0] < [i for i, l in enumerate(_L) if "AndySDR-Setup.exe" in l][0] and _lk[1] > _L.index(":relaunch")
_d = _tf.mkdtemp(); assert not _u.update_in_progress(_d)
open(os.path.join(_d, "updating.lock"), "w").close(); assert _u.update_in_progress(_d)
os.utime(os.path.join(_d, "updating.lock"), (0, 0)); assert not _u.update_in_progress(_d)
print("update lock ok")
