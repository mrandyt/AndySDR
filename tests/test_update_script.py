"""The update task's batch file: real Windows quoting (no Python \\" escapes), installer first, AndySDR started after."""
from andysdr.updater import update_script


def test_script():
    exe = r"C:\Program Files\AndySDR\AndySDR.exe"
    s = update_script([r"C:\Program Files\AndySDR\_update\AndySDR-Setup.exe", "/SILENT"], exe,
                      r"C:\Users\sdr\AppData\Roaming\AndySDR\logs\update-task.log")
    assert '\\"' not in s
    lines = s.split("\r\n")
    assert lines[1] == r'"C:\Program Files\AndySDR\_update\AndySDR-Setup.exe" /SILENT'
    assert r'explorer.exe "C:\Program Files\AndySDR\AndySDR.exe"' in lines
    assert any(l.startswith("tasklist") and l.endswith(r'start "" "C:\Program Files\AndySDR\AndySDR.exe"') for l in lines)
    s2 = update_script(["x.exe"], exe, "l.log", "--server")
    assert r'start "" "C:\Program Files\AndySDR\AndySDR.exe" --server' in s2


if __name__ == "__main__":
    test_script()
    print("ok")
