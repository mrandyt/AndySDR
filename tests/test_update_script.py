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
    assert any(l.startswith("tasklist") and l.endswith(r'start "" "C:\Program Files\AndySDR\AndySDR.exe"') for l in lines)
    s2 = update_script(["x.exe"], exe, "l.log", "--server")
    assert r'start "" "C:\Program Files\AndySDR\AndySDR.exe" --server' in s2


if __name__ == "__main__":
    test_script()
    print("ok")
