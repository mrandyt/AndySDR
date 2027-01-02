"""AndySDR self-update: looks for a newer GitHub Release, downloads it, installs it and restarts.

How it works
  * Checks  https://api.github.com/repos/<repo>/releases/latest  (public, no login) a little after
    start-up and then every 12 hours, plus whenever you press "Check for updates".
  * A pop-up in the GUI (on the radio PC and on any remote browser) tells you about the new version
    and asks what to do.  Nothing is downloaded or installed unless you say so - unless you tick
    "download automatically", in which case it only downloads and then asks before installing.
  * The download comes from this program's own GitHub releases only, is saved under
    %APPDATA%\\AndySDR\\updates, and is checked against its size and the SHA-256 that GitHub publishes.
  * Installed copy (made by AndySDR-Setup.exe): the installer is run silently and AndySDR restarts.
  * Portable copy (the unzipped folder): the new files are copied over the old ones and AndySDR restarts.
  * Running from source: you are shown the release page instead (git pull / re-download).
"""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import ssl
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile

from .config import APP_NAME, GITHUB_REPO, VERSION, app_dir, data_dir, resource_dir

log = logging.getLogger("andysdr.updater")
from .quietlog import swallowed  # noqa: E402

CHECK_EVERY = 12 * 3600           # seconds between automatic checks
AUTO_CHECK_EVERY = 3 * 3600      # ... and when updates install by themselves
FIRST_CHECK_DELAY = 25            # seconds after start-up (let the radio settle first)
INSTALLER_ASSET = "AndySDR-Setup.exe"
PORTABLE_ASSET = "AndySDR-windows.zip"
MAX_NOTES = 6000
UA = f"{APP_NAME}/{VERSION} (updater)"


def parse_version(text):
    """'v1.5.0' / '1.5' / '1.5.0-beta' -> (1, 5, 0).  Unparseable -> ()."""
    m = re.match(r"^\s*[vV]?(\d+(?:\.\d+){0,3})", str(text or ""))
    if not m:
        return ()
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(latest, current):
    a, b = parse_version(latest), parse_version(current)
    return bool(a) and bool(b) and a > b


UPDATE_LOCK = "updating.lock"     # in the logs folder while an update installs
TASK_MARK = "task_started.txt"    # in the updates folder: the update task writes it the moment it starts
TASK_FAILED = "task_failed.txt"   # in the updates folder: the watchdog saw the task never start
WATCHDOG_WAIT_S = 45              # how long the watchdog waits for the task to show signs of life
UPDATE_LOCK_MAX_AGE = 15 * 60     # older than this = a crashed update: ignore it


def update_in_progress(log_dir):
    """True while the update task is installing (its lock file is fresh): AndySDR must not start then."""
    try:
        return time.time() - os.path.getmtime(os.path.join(log_dir, UPDATE_LOCK)) < UPDATE_LOCK_MAX_AGE
    except OSError:
        return False


def task_watchdog_script(exe, logf, mark, lock, flag, relaunch=""):
    """A hidden batch file, on the desktop, started next to the update task.

    14 Dec 2026: over Remote Desktop the old task's AndySDR.exe died as it started (0xC0000142), nothing was installed
    and AndySDR stayed closed. And the new background task ("AndySDR Updater") can't put AndySDR on the desktop. So this:
      1. waits up to WATCHDOG_WAIT_S for the task to start (it writes `mark`); if it never does, notes it in `flag`
         (the next install asks Windows instead) and starts AndySDR again;
      2. waits up to 2 min for the install script to start (it writes `lock`); if it doesn't (e.g. the download did not
         match GitHub's checksum), starts AndySDR again;
      3. waits up to 15 min for the install to finish (`lock` removed), then starts AndySDR if nothing has."""
    q = lambda x: '"' + x + '"'
    tries = max(1, WATCHDOG_WAIT_S // 5)
    start_it = [
        "ping -n 9 127.0.0.1 > nul",
        'tasklist /FI "IMAGENAME eq AndySDR.exe" /NH > "%TEMP%\\andysdr_wd.txt" 2>nul',
        f'findstr /I /C:"AndySDR.exe" "%TEMP%\\andysdr_wd.txt" > nul || start "" {q(exe)} {relaunch}'.rstrip(),
        'del /f /q "%TEMP%\\andysdr_wd.txt" > nul 2>&1',
    ]
    return "\r\n".join([
        "@echo off",
        "set n=0",
        ":wait",
        "ping -n 6 127.0.0.1 > nul",
        f"if exist {q(mark)} goto started",
        f"if exist {q(lock)} goto running",
        "set /a n+=1",
        f"if %n% lss {tries} goto wait",
        f"echo %date% %time% WARNING update task did not start - AndySDR started again without updating >> {q(logf)}",
        f"echo %date% %time% > {q(flag)}",
        "goto start",
        ":started",
        "set n=0",
        ":wait2",
        f"if exist {q(lock)} goto running",
        "ping -n 6 127.0.0.1 > nul",
        "set /a n+=1",
        "if %n% lss 24 goto wait2",
        f"echo %date% %time% WARNING update task stopped before installing - AndySDR started again >> {q(logf)}",
        "goto start",
        ":running",
        "set n=0",
        ":wait3",
        f"if not exist {q(lock)} goto start",
        "ping -n 6 127.0.0.1 > nul",
        "set /a n+=1",
        "if %n% lss 180 goto wait3",
        ":start",
    ] + start_it + [
        'del "%~f0"',
        "exit",
    ]) + "\r\n"


def update_script(args, exe, logf, relaunch="", interactive=True):
    """The batch file the update task runs: the installer, a note of how it went, then AndySDR again through Explorer
    (so with your normal rights, not elevated). interactive=False: the task runs in the background ("AndySDR Updater",
    no desktop) - it must not start AndySDR (it would run unseen in session 0); the watchdog on the desktop does that."""
    q = lambda x: '"' + x + '"'
    line = " ".join(q(a) if (" " in a or "\\" in a) else a for a in args)
    after = f"explorer.exe {q(exe)}" if relaunch not in ("--server", "--browser") else f'start "" {q(exe)} {relaunch}'
    import ntpath                                       # a batch file: always Windows paths
    lock = q(ntpath.join(ntpath.dirname(logf), UPDATE_LOCK))
    # 21 Dec: the installer stopped with code 5 (a file in the program folder was in use) and left the new program next to
    # the old web pages.  AndySDR.exe was already gone, so a decoder or helper started from the program folder was the
    # likely holder: every program running from this folder (the installer's own _update copy apart) is ended first.
    inst = ntpath.dirname(exe)
    setup_log = next((a[5:] for a in args if a.startswith("/LOG=")), "")
    keep_log = [f'copy /y "{setup_log}" "{setup_log}.first" > nul 2>&1'] if setup_log else []   # the retry would overwrite it
    free = ('powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "Get-Process | Where-Object { '
            "$_.Path -like '" + inst + "\\*' -and $_.Path -notlike '*\\_update\\*' } | Stop-Process -Force\" > nul 2>&1")
    text = "\r\n".join([
        "@echo off",
        # While this runs, an AndySDR started by hand (or by Windows) closes straight away: on 7 Dec one was opened
        # mid-install, held its files and the installer hung for good. Removed again before AndySDR is relaunched.
        f"echo %date% %time% > {lock}",
        # AndySDR asked for this update and is closing. Give it a moment, then make sure no copy is left holding its
        # files: on 7 Dec a stuck thread kept AndySDR.exe alive, the installer hit a file-in-use prompt, aborted
        # (code 5) and the update rolled back without a word. A second go covers a file that was still being released.
        "ping -n 4 127.0.0.1 > nul",
        "taskkill /F /IM AndySDR.exe > nul 2>&1",
        free,
        "ping -n 2 127.0.0.1 > nul",
        line,
        "set rc=%errorlevel%",
        f"echo %date% %time% INFO update task: installer finished with code %rc% >> {q(logf)}",
        'if "%rc%"=="0" goto relaunch',
    ] + keep_log + [
        "taskkill /F /IM AndySDR.exe > nul 2>&1",
        free,
        "ping -n 6 127.0.0.1 > nul",
        line,
        "set rc=%errorlevel%",
        f"echo %date% %time% INFO update task: installer retry finished with code %rc% >> {q(logf)}",
        ":relaunch",
        f"del /f /q {lock} > nul 2>&1",
    ] + ([] if interactive else [
        f"echo %date% %time% INFO update task: done - AndySDR is started on the desktop by the update watchdog >> {q(logf)}",
        "exit",
        "",
        "STOP"]) + [
        "ping -n 3 127.0.0.1 > nul",
        after,
        "ping -n 11 127.0.0.1 > nul",
        # Explorer did not start it (no desktop session to hand it to?): start it directly rather than leave the radio off
        # No pipe into find: on Andy's PC "tasklist | find" never ended, so every update left a "find" console open on
        # the taskbar and never wrote "started again" (8 Dec). A file in between always ends.
        f'tasklist /FI "IMAGENAME eq AndySDR.exe" /NH > "%TEMP%\\andysdr_tl.txt" 2>nul',
        f'findstr /I /C:"AndySDR.exe" "%TEMP%\\andysdr_tl.txt" > nul || start "" {q(exe)} {relaunch}'.rstrip(),
        'del /f /q "%TEMP%\\andysdr_tl.txt" > nul 2>&1',
        f"echo %date% %time% INFO update task: AndySDR started again >> {q(logf)}",
        "exit",          # close the helper console so no ping/find window is left on screen
        ""])
    return text.split("\r\nSTOP\r\n")[0]


def install_mode():
    """installer = made by AndySDR-Setup.exe, portable = unzipped folder, source = python run_andysdr.py"""
    if not getattr(sys, "frozen", False):
        return "source"
    if os.path.exists(os.path.join(app_dir(), "unins000.exe")):
        return "installer"
    return "portable"


def incomplete_install(now_gap=1800):
    """'' when the program folder looks whole, else a sentence saying what is wrong.
    21 Dec 2026: an installer that stopped half way (a file in use) left the new AndySDR.exe beside the screens of the
    version before; nothing said so.  Every build writes the program and the screens within minutes of each other, so a
    screen file hours older than the program means the update did not finish."""
    try:
        if install_mode() != "installer":
            return ""
        exe = os.path.join(app_dir(), "AndySDR.exe")
        page = os.path.join(resource_dir(), "web", "index.html")
        gap = os.path.getmtime(exe) - os.path.getmtime(page)
    except OSError:
        return ""
    if gap > now_gap:
        return ("The last update stopped half way: the program is new but its screens are from an older version, so some "
                "buttons may be missing. Press Check for updates (Settings > Updates & system) or run AndySDR-Setup.exe "
                "again. The installer's own notes are in the logs folder (setup.log).")
    return ""


class Updater:
    def __init__(self, settings, notify, shutdown, api_url=None, allowed_prefix=None, mode=None, page_url=None):
        """notify(kind, payload) pushes to every client; shutdown() stops the radio before we exit."""
        self.s = settings
        self.notify = notify
        self.shutdown = shutdown
        self.api_url = api_url or f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
        self.allowed_prefix = allowed_prefix or f"https://github.com/{GITHUB_REPO}/releases/download/"
        self.page_url = page_url or f"https://github.com/{GITHUB_REPO}/releases/latest"
        self.mode = mode or install_mode()
        self.dir = os.path.join(data_dir(), "updates")
        self.lock = threading.Lock()
        self.busy = False
        self.stop_flag = False
        self.state = "idle"        # idle | checking | uptodate | available | downloading | ready | installing | error
        self.error = ""
        self.release = None        # dict about the newest release (see _parse_release)
        self.progress = 0.0
        self.file = ""             # downloaded file (installer or zip)
        self.file_version = ""     # version that file belongs to
        self.manual = False        # the last check was asked for by the user
        self._last_prog = 0.0
        self.on_ready = None       # called when a download is ready to install (the server installs it when the radio is free)
        # the update task failed to start last time (watchdog note): this install asks Windows for permission instead
        self.task_failed = False
        try:
            fp = os.path.join(self.dir, TASK_FAILED)
            if os.path.exists(fp):
                os.remove(fp)
                self.task_failed = True
                log.warning("the update task did not start last time - the next update will ask Windows for permission")
        except OSError:
            pass

    # ------------------------------------------------------------------ status
    def status(self):
        r = self.release or {}
        return {
            "state": self.state, "current": VERSION, "latest": r.get("version", ""),
            "notes": r.get("notes", ""), "name": r.get("name", ""), "url": r.get("page", ""),
            "size": r.get("size", 0), "mode": self.mode, "progress": round(self.progress, 3),
            "error": self.error, "manual": self.manual,
            "skipped": bool(r) and self.s.get("update_skip", "") == r.get("version"),
            "checked": self.s.get("update_last_check", 0),
            "can_install": self.mode in ("installer", "portable") and bool(r.get("asset_url")),
            "task_failed": self.task_failed, "auto": self.auto_ok(),
        }

    # ------------------------------------------------------------------ installing by itself (Andy, 2 Jan 2027)
    def auto_ok(self):
        """May the newest version install without a button press?  Not when you switched that off or skipped the version; not when
        Windows would ask for permission (nobody is there to click Yes, and AndySDR would be closed meanwhile); and only once for
        each version, so an install that did not work is never repeated over and over."""
        v = (self.release or {}).get("version") or ""
        if not v or not self.s.get("update_auto_install", True) or not self.s.get("update_check", True):
            return False
        if self.mode != "installer" or self.task_failed or self.s.get("update_skip", "") == v:
            return False
        return self.s.get("update_auto_tried", "") != v

    def install_by_itself(self):
        """Install the waiting update unattended.  False: it has to wait for your button press after all."""
        if self.state != "ready" or not self.auto_ok():
            return False
        if not task_available():
            log.info("the update waits for your press: Windows would ask for permission here")
            self.s["update_auto_tried"] = self.release["version"]
            self._set("ready")
            return False
        self.s["update_auto_tried"] = self.release["version"]
        self.s.save()
        self.install()
        return True

    def _set(self, state, **kw):
        self.state = state
        for k, v in kw.items():
            setattr(self, k, v)
        self.notify("update", self.status())
        if state == "ready" and self.on_ready:
            self.on_ready()

    # ------------------------------------------------------------------ background loop
    def start(self):
        threading.Thread(target=self._loop, name="updater", daemon=True).start()

    def _loop(self):
        time.sleep(FIRST_CHECK_DELAY)
        first = True
        while not self.stop_flag:
            try:
                last = float(self.s.get("update_last_check", 0) or 0)
                auto = bool(self.s.get("update_auto_install", True)) and self.mode == "installer"
                every = 0 if (auto and first) else AUTO_CHECK_EVERY if auto else CHECK_EVERY
                first = False
                if self.s.get("update_check", True) and time.time() - last >= every - 60 \
                        and self.state in ("idle", "uptodate", "error", "available"):
                    self.check(manual=False, wait=True)
            except Exception:
                log.exception("update loop")
            for _ in range(600):           # wake up every 10 min to see whether a check is due
                if self.stop_flag:
                    return
                time.sleep(1)

    # ------------------------------------------------------------------ check
    def check(self, manual=True, wait=False):
        """Look for a newer release.  Runs in its own thread unless wait=True."""
        with self.lock:
            if self.busy or self.state in ("downloading", "installing"):
                return
            self.busy = True
        if not wait:
            threading.Thread(target=self._check, args=(manual,), name="update-check", daemon=True).start()
        else:
            self._check(manual)

    def _check(self, manual):
        auto_dl = False
        try:
            prev = self.state
            self.manual = manual
            if manual:
                self.s["update_skip"] = ""           # asking yourself overrides "skip this version"
                self._set("checking", error="")
            try:
                data = self._get_json(self.api_url)
            except urllib.error.HTTPError as e:
                if e.code not in (403, 429):
                    raise
                # GitHub's API lets one internet connection ask only a few times an hour (shared with every other
                # program and PC on it).  The ordinary "latest release" web page is not limited that way.
                log.info("GitHub API is limiting requests - reading the latest-release page instead")
                data = self._latest_from_page()
            rel = self._parse_release(data)
            self.s["update_last_check"] = time.time()
            self.s.save()
            if rel and is_newer(rel["version"], VERSION):
                self.release = rel
                if prev == "ready" and self.file and os.path.exists(self.file) \
                        and self.file_version == rel["version"]:
                    self._set("ready")
                else:
                    self._set("available")
                    auto_dl = bool((self.s.get("update_auto_download", False) or self.auto_ok()) and rel["asset_url"]
                                   and self.mode != "source" and self.s.get("update_skip", "") != rel["version"])
                log.info("update available: %s (running %s)", rel["version"], VERSION)
            else:
                self.release = None
                self._set("uptodate")
        except Exception as e:
            log.warning("update check failed: %s", e)
            if manual:
                self._set("error", error=_friendly(e))
            else:
                self._set("idle")          # silent when offline - try again later
        finally:
            self.busy = False
        if auto_dl:
            self.download()

    def _get_json(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
        with _urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    def _latest_from_page(self):
        """The newest release worked out from the release web page (no API, so no hourly limit).  No SHA-256 or notes."""
        loc = _redirect_target(urllib.request.Request(self.page_url, headers={"User-Agent": UA}))
        m = re.search(r"/tag/([^/?#]+)$", loc or "")
        if not m:
            raise IOError("could not read the latest version from GitHub")
        tag = urllib.parse.unquote(m.group(1))
        base = self.allowed_prefix + urllib.parse.quote(tag) + "/"
        assets = []
        for name in (INSTALLER_ASSET, PORTABLE_ASSET):
            size = 0
            try:
                with _urlopen(urllib.request.Request(base + name, method="HEAD", headers={"User-Agent": UA}), timeout=20) as r:
                    size = int(r.headers.get("Content-Length") or 0)
            except Exception:                        # noqa: BLE001
                swallowed(log, "updater:206")
            assets.append({"name": name, "browser_download_url": base + name, "size": size})
        return {"tag_name": tag, "html_url": self.page_url, "assets": assets,
                "body": "GitHub is limiting requests just now, so the release notes are not shown here - they are on the release page."}

    def _parse_release(self, d):
        if not isinstance(d, dict) or d.get("draft") or d.get("prerelease"):
            return None
        ver = str(d.get("tag_name", "")).lstrip("vV")
        if not parse_version(ver):
            return None
        want = INSTALLER_ASSET if self.mode == "installer" else PORTABLE_ASSET
        asset = None
        for a in d.get("assets", []):
            if a.get("name") == want:
                asset = a
        url = (asset or {}).get("browser_download_url", "")
        if url and not url.startswith(self.allowed_prefix):
            log.warning("ignoring release asset outside %s: %s", self.allowed_prefix, url)
            asset, url = None, ""
        digest = str((asset or {}).get("digest") or "")
        return {
            "version": ver, "name": d.get("name") or f"{APP_NAME} {ver}",
            "notes": str(d.get("body") or "")[:MAX_NOTES],
            "page": d.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest",
            "asset_name": want if asset else "", "asset_url": url,
            "size": int((asset or {}).get("size") or 0),
            "sha256": digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else "",
        }

    # ------------------------------------------------------------------ download
    def download(self):
        with self.lock:
            if self.busy or self.state == "downloading" or not self.release or not self.release["asset_url"]:
                return
            self.busy = True
        threading.Thread(target=self._download, name="update-download", daemon=True).start()

    def _download(self):
        rel = self.release
        try:
            os.makedirs(self.dir, exist_ok=True)
            for f in os.listdir(self.dir):           # old downloads are no longer needed
                p = os.path.join(self.dir, f)
                if os.path.isfile(p):
                    os.remove(p)
            dest = os.path.join(self.dir, rel["asset_name"])
            part = dest + ".part"
            self._set("downloading", progress=0.0, error="")
            req = urllib.request.Request(rel["asset_url"], headers={"User-Agent": UA})
            h = hashlib.sha256()
            got = 0
            with _urlopen(req, timeout=30) as r, open(part, "wb") as out:
                total = int(r.headers.get("Content-Length") or rel["size"] or 0)
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    if total:
                        self._progress(got / total)
            if rel["size"] and got != rel["size"]:
                raise IOError(f"download incomplete ({got} of {rel['size']} bytes)")
            if rel["sha256"] and h.hexdigest() != rel["sha256"]:
                raise IOError("download failed its SHA-256 check - it was not installed")
            if dest.endswith(".zip") and not zipfile.is_zipfile(part):
                raise IOError("downloaded file is not a valid zip")
            os.replace(part, dest)
            self.file, self.file_version = dest, rel["version"]
            log.info("update %s downloaded to %s", rel["version"], dest)
            self._set("ready", progress=1.0)
        except Exception as e:
            log.exception("update download")
            self._set("error", error=_friendly(e))
            try:
                os.remove(os.path.join(self.dir, rel["asset_name"] + ".part"))
            except OSError:
                pass
        finally:
            self.busy = False

    def _progress(self, frac):
        self.progress = frac
        now = time.time()
        if now - self._last_prog > 0.25 or frac >= 1:
            self._last_prog = now
            self.notify("update_progress", {"progress": round(frac, 3)})

    # ------------------------------------------------------------------ skip / install
    def skip(self):
        if self.release:
            self.s["update_skip"] = self.release["version"]
            self.s.save()
            self.notify("update", self.status())

    def open_page(self):
        webbrowser.open(self.release["page"] if self.release else f"https://github.com/{GITHUB_REPO}/releases/latest")

    def install(self):
        """Run the downloaded update, then quit so the new version can replace this one."""
        if self.state == "installing":
            return                                       # a second press while it is already installing (13 Dec: an error in the log)
        if self.state != "ready" or not self.file or not os.path.exists(self.file):
            raise RuntimeError("No downloaded update is ready")
        if os.name != "nt":
            raise RuntimeError("Installing updates is only supported on Windows")
        relaunch = [a for a in sys.argv[1:] if a in ("--server", "--browser")]
        watchdog = None
        task = task_available() if (self.mode == "installer" and not self.task_failed) else None
        if task:
            # no Windows prompt: the elevated "AndySDR Update" task checks this file against GitHub and installs it
            with open(os.path.join(self.dir, "relaunch.txt"), "w", encoding="utf-8") as f:
                f.write(relaunch[0] if relaunch else "")
            cmd = ["schtasks", "/run", "/tn", task]
            popen = dict(creationflags=0x08000000)
            mark = os.path.join(self.dir, TASK_MARK)
            try:
                os.remove(mark)
            except OSError:
                pass
            logs = os.path.join(data_dir(), "logs")
            watchdog = os.path.join(self.dir, "update_watchdog.cmd")
            with open(watchdog, "w", encoding="mbcs" if os.name == "nt" else "utf-8", newline="") as f:
                f.write(task_watchdog_script(os.path.join(app_dir(), "AndySDR.exe"), os.path.join(logs, "update-task.log"),
                                             mark, os.path.join(logs, UPDATE_LOCK), os.path.join(self.dir, TASK_FAILED),
                                             relaunch[0] if relaunch else ""))
        elif self.mode == "installer":
            cmd = [self.file, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS",
                   "/RELAUNCH=1"]
            if relaunch:
                cmd.append("/LAUNCHARGS=" + relaunch[0])
            popen = dict(creationflags=0x00000008 | 0x00000200)           # DETACHED_PROCESS | NEW_PROCESS_GROUP
        elif self.mode == "portable":
            script = self._portable_script(relaunch)
            cmd = ["cmd", "/c", script]
            popen = dict(creationflags=0x08000000 | 0x00000200)   # NO_WINDOW | NEW_GROUP (DETACHED would make NO_WINDOW ignored)
        else:
            raise RuntimeError("This copy runs from source - update it with git pull or download the release")
        self._set("installing")
        log.info("installing update: %s", cmd)
        try:
            self.shutdown()                 # release the radio cleanly BEFORE the installer can close us mid-stream
        except Exception:
            log.exception("shutdown before update")
        if watchdog:
            try:
                subprocess.Popen(["cmd.exe", "/c", watchdog], close_fds=True, cwd=self.dir,
                                 creationflags=0x08000000 | 0x00000200)          # hidden, own group: outlives us
            except Exception:                            # noqa: BLE001
                log.exception("update watchdog")
        subprocess.Popen(cmd, close_fds=True, cwd=self.dir, **popen)
        threading.Thread(target=self._quit_soon, name="update-quit", daemon=True).start()

    def _quit_soon(self):
        time.sleep(1.5)                 # let the "installing" message reach the screen
        try:
            self.shutdown()
        except Exception:
            log.exception("shutdown before update")
        os._exit(0)

    def _portable_script(self, relaunch):
        """Unzip the new version and write a batch file that copies it over this folder after we exit."""
        target = os.path.abspath(app_dir())
        if not os.access(target, os.W_OK):
            raise RuntimeError(f"No permission to write to {target} - run AndySDR as administrator "
                               f"or unzip {self.file} yourself")
        stage = os.path.join(self.dir, "unpacked")
        shutil.rmtree(stage, ignore_errors=True)
        _safe_extract(self.file, stage)
        src = stage
        inner = os.path.join(stage, "AndySDR")
        if os.path.isfile(os.path.join(inner, "AndySDR.exe")):
            src = inner
        if not os.path.isfile(os.path.join(src, "AndySDR.exe")):
            raise RuntimeError("The update zip does not contain AndySDR.exe")
        exe = os.path.join(target, "AndySDR.exe")
        script = os.path.join(self.dir, "apply_update.cmd")
        lines = [
            "@echo off",
            "timeout /t 3 /nobreak >nul",
            # /IS /IT: replace files even if they look identical; retries wait for AndySDR to release them
            f'robocopy "{src}" "{target}" /E /IS /IT /R:30 /W:2 /NFL /NDL /NJH /NJS /NP >nul',
            "if errorlevel 8 goto failed",
            f'start "" "{exe}" {" ".join(relaunch)}',
            f'rmdir /s /q "{stage}"',
            "goto end",
            ":failed",
            f'echo Update failed - copy the files from "{src}" over "{target}" by hand > "{os.path.join(self.dir, "update_failed.txt")}"',
            f'start "" "{exe}" {" ".join(relaunch)}',
            ":end",
            "del \"%~f0\"",
        ]
        with open(script, "w", encoding="utf-8", newline="\r\n") as f:
            f.write("\n".join(lines) + "\n")
        return script


def _safe_extract(zpath, dest):
    os.makedirs(dest, exist_ok=True)
    root = os.path.realpath(dest)
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            out = os.path.realpath(os.path.join(dest, info.filename))
            if out != root and not out.startswith(root + os.sep):
                raise IOError("unsafe path in update zip")
        z.extractall(dest)


def _certifi_context():
    """A TLS context using the CA list that ships with the 'certifi' package (None if it isn't there)."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


_USE_BUNDLED_CA = False          # set once the PC's own certificate store has been shown not to verify GitHub


def _urlopen(req, timeout):
    """urllib.request.urlopen, but if the PC's own certificate store cannot verify GitHub (seen with some
    frozen builds, antivirus or old Windows root stores) retry once with the bundled CA list.

    Once that has happened the bundled list is used first for the rest of the session: on a PC whose store never
    verifies GitHub, every check and every download was otherwise making a doomed connection first."""
    global _USE_BUNDLED_CA
    if _USE_BUNDLED_CA:
        ctx = _certifi_context()
        if ctx is not None:
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        _USE_BUNDLED_CA = False
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY" in str(e) or isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
            ctx = _certifi_context()
            if ctx is not None:
                log.info("system certificates failed - using the bundled CA list from now on")
                _USE_BUNDLED_CA = True
                return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        raise


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _redirect_target(req, timeout=20):
    """Where a web address redirects to (without following it)."""
    def attempt(ctx):
        handlers = [_NoRedirect] + ([urllib.request.HTTPSHandler(context=ctx)] if ctx else [])
        try:
            with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as r:
                return r.headers.get("Location") or r.geturl()
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                return e.headers.get("Location", "")
            raise
    global _USE_BUNDLED_CA
    if _USE_BUNDLED_CA:
        ctx = _certifi_context()
        if ctx is not None:
            return attempt(ctx)
    try:
        return attempt(None)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY" in str(e) or isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
            ctx = _certifi_context()
            if ctx is not None:
                log.info("system certificates failed - using the bundled CA list from now on")
                _USE_BUNDLED_CA = True
                return attempt(ctx)
        raise


def _friendly(e):
    s = str(e)
    low = s.lower()
    if "403" in s or "rate limit" in low:
        return "GitHub is limiting requests right now - try again in a few minutes."
    if "404" in s:
        return "No published release was found on GitHub yet."
    if "certificate" in low or "ssl" in low:
        return ("Could not make a secure connection to GitHub (certificate problem). Check the PC's date and time, "
                "and whether antivirus / a proxy is inspecting HTTPS. Detail: " + s[:160])
    if "getaddrinfo" in low or "name or service" in low or "11001" in s:
        return "Could not look up github.com (DNS) - check the internet connection or DNS settings."
    if "timed out" in low:
        return "GitHub did not answer in time - check the internet connection, firewall or proxy."
    if "10061" in s or "refused" in low or "10013" in s or "forbidden by its access" in low:
        return "Could not reach GitHub - check the internet connection; it may be refused or blocked by a firewall, security software or proxy. Detail: " + s[:160]
    if "urlopen error" in s or "remote end closed" in low or "reset" in low:
        return "Could not reach GitHub - check the internet connection. Detail: " + s[:160]
    return s[:300]


# ---------------------------------------------------------------------- updating without the Windows prompt
# The installer (which Windows already asked about once) registers a scheduled task, "AndySDR Update", that runs
# "AndySDR.exe --apply-update" with administrator rights.  AndySDR starts that task instead of the installer, so the
# Windows "allow changes" prompt never appears again.  The task does not trust the file it is given: it asks GitHub
# itself for the latest release and its SHA-256, checks the downloaded installer against it, copies it into the
# program folder (which normal programs cannot write to), checks it again there and only then runs it.

TASK_NAME = "AndySDR Updater"        # background ("whether logged on or not", no password): works over Remote Desktop
OLD_TASK_NAME = "AndySDR Update"     # runs on the desktop: fails to start over Remote Desktop (0xC0000142, 14 Dec)


def task_available():
    """The name of the update task to use (the background one when the installer has made it), or None."""
    if os.name != "nt":
        return None
    for name in (TASK_NAME, OLD_TASK_NAME):
        try:
            r = subprocess.run(["schtasks", "/query", "/tn", name], capture_output=True, timeout=15,
                               creationflags=0x08000000)
            if r.returncode == 0:
                return name
        except Exception:      # noqa: BLE001
            pass
    return None


def _session_id():
    """This process's Windows session: 0 = the background (no desktop), as the "AndySDR Updater" task runs."""
    try:
        import ctypes
        sid = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:      # noqa: BLE001
        pass
    return None


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def apply_update():
    """Run as the elevated scheduled task.  Returns a process exit code."""
    logging.basicConfig(filename=os.path.join(data_dir(), "logs", "update-task.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:                                                 # tell the watchdog the task did start
        with open(os.path.join(data_dir(), "updates", TASK_MARK), "w", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
    except OSError:
        pass
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
                                     headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
        with _urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        want = None
        for a in d.get("assets", []):
            if a.get("name") == INSTALLER_ASSET:
                want = str(a.get("digest") or "")
        if not want or not want.lower().startswith("sha256:"):
            log.error("update task: the release has no SHA-256 for %s - not installing", INSTALLER_ASSET)
            return 2
        want = want.split(":", 1)[1].lower()
        src = None
        upd = os.path.join(data_dir(), "updates")
        for name in os.listdir(upd):
            p = os.path.join(upd, name)
            if name.lower().endswith(".exe") and os.path.isfile(p) and _sha256(p) == want:
                src = p
        if not src:
            log.error("update task: no downloaded installer matches GitHub's SHA-256 - not installing")
            return 3
        safe_dir = os.path.join(app_dir(), "_update")
        os.makedirs(safe_dir, exist_ok=True)
        dst = os.path.join(safe_dir, "AndySDR-Setup.exe")
        shutil.copyfile(src, dst)
        if _sha256(dst) != want:
            log.error("update task: copy does not match - not installing")
            return 4
        # AndySDR asked for this and is quitting; give it 20 s, then end any copy still running (a hung one would
        # otherwise keep its files locked and the installer would quietly leave the old version in place)
        me = os.getpid()
        for _ in range(20):
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq AndySDR.exe", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, creationflags=0x08000000).stdout
            pids = [int(x.split('","')[1]) for x in out.splitlines() if x.startswith('"AndySDR') and '","' in x]
            if not [p for p in pids if p != me]:
                break
            time.sleep(1)
        else:
            log.warning("update task: AndySDR still running after 20 s - ending it")
            subprocess.run(["taskkill", "/F", "/IM", "AndySDR.exe", "/FI", f"PID ne {me}"], capture_output=True,
                           creationflags=0x08000000)
            time.sleep(2)
        args = [dst, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS",
                "/LOGCLOSEAPPLICATIONS", "/LOG=" + os.path.join(data_dir(), "logs", "setup.log")]     # says which file held an update up
        relaunch = ""
        try:
            with open(os.path.join(upd, "relaunch.txt"), encoding="utf-8") as f:
                relaunch = f.read().strip()
        except OSError:
            pass
        # the background task ("AndySDR Updater") runs in session 0 with no desktop: anything it starts would run unseen,
        # so neither the installer nor the script starts AndySDR there - the watchdog on the desktop does
        interactive = _session_id() != 0
        log.info("update task: running %s", "on the desktop" if interactive else "in the background (no desktop)")
        if interactive and relaunch in ("--server", "--browser"):
            args += ["/RELAUNCH=1", "/LAUNCHARGS=" + relaunch]
        # This helper is itself AndySDR.exe from the program folder, so the installer closes it as it replaces the
        # files.  Hand the job to a small command window that lives outside the program folder: it runs the installer,
        # writes down how it went and starts AndySDR again (through Explorer, so with normal rights, not elevated).
        exe = os.path.join(app_dir(), "AndySDR.exe")
        logf = os.path.join(data_dir(), "logs", "update-task.log")
        script = os.path.join(upd, "run-update.cmd")
        with open(script, "w", encoding="mbcs" if os.name == "nt" else "utf-8", newline="") as f:
            f.write(update_script(args, exe, logf, relaunch, interactive))
        log.info("update task: installing %s", args)
        # the steps go in a batch file: passed on a command line, Python's \" quoting is not understood by cmd.exe and the
        # restart got a broken path (3-4 Dec: AndySDR never came back by itself after an update)
        # CREATE_NO_WINDOW only. With DETACHED_PROCESS as well, Windows ignores NO_WINDOW and cmd has no console at
        # all, so every ping / tasklist / find inside the batch opened its own console window - the "ping" and "find"
        # windows left on the taskbar after each update (8 Dec). One hidden console is shared by all of them instead.
        subprocess.Popen(["cmd.exe", "/c", script], cwd=os.environ.get("TEMP", "C:\\Windows\\Temp"),
                         creationflags=0x08000000 | 0x00000200)          # no window, own process group
        return 0
    except Exception:      # noqa: BLE001
        log.exception("update task failed")
        return 1
