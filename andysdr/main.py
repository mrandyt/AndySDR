"""AndySDR entry point.

    AndySDR.exe                 desktop window + network server
    AndySDR.exe --server        headless server only (control it from another PC's browser)
    AndySDR.exe --browser       open the GUI in your normal web browser instead of a window
    AndySDR.exe --port 8045     change the network port
"""
import argparse
import asyncio
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time
import webbrowser

from . import autostart
from . import childjob
from . import keepalive
from .config import APP_NAME, VERSION, Settings, app_dir, data_dir
from .engine import Radio
from .server import Server, lan_addresses


_fault_file = None



AUTOPLAY = "--autoplay-policy=no-user-gesture-required"     # the window may start its sound by itself (AUDIO ON is remembered, 29 Dec 2026)


def _no_gpu_window():
    """Draw the window with the processor, not the graphics chip.  On Intel graphics the constantly redrawn scope leaked
    Windows' graphics memory (pool tag Vi54, dxgmms2.sys): 6 MB a minute, 3.5 GB overnight, all given back when AndySDR
    closed (28 Dec 2026).  WebView2 reads this variable as it starts; anything already set there is kept."""
    key = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
    have = os.environ.get(key, "")
    for arg in ("--disable-gpu", AUTOPLAY):
        if arg not in have.split() and not (arg is AUTOPLAY and "--autoplay-policy=" in have):
            have = (have + " " + arg).strip()
    os.environ[key] = have


def _start_webview(webview):
    """Start the window with a PERMANENT browser profile.  pywebview's default is private mode, which throws away
    everything the screen remembers (waterfall size, signal meter, filters...) each time AndySDR closes - Andy's
    waterfall size kept resetting (10 Dec 2026)."""
    from .config import data_dir
    _no_gpu_window()
    try:
        webview.start(private_mode=False, storage_path=os.path.join(data_dir(), "webview"))
    except TypeError:                                    # very old pywebview without these options
        webview.start()

def setup_logging():
    logfile = os.path.join(data_dir(), "logs", "andysdr.log")
    try:
        if os.path.getsize(logfile) > 20 * 1024 * 1024:          # a runaway log from an older version: start afresh
            os.remove(logfile)
    except OSError:
        pass
    handlers = [logging.handlers.RotatingFileHandler(logfile, maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8")]
    if sys.stdout and sys.stdout.isatty():
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:                                     # a hard crash in a driver DLL leaves a trace in the log folder
        import faulthandler
        global _fault_file
        _fault_file = open(os.path.join(os.path.dirname(logfile), "crash.txt"), "a", encoding="utf-8")
        faulthandler.enable(_fault_file, all_threads=True)
    except Exception:
        pass
    return logfile


def port_in_use(port, wait=0.0):
    """True if something is already listening on this PC's `port` (waits up to `wait` s for it to be released)."""
    end = time.time() + wait
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as c:
            c.settimeout(0.5)
            busy = c.connect_ex(("127.0.0.1", int(port))) == 0
        if not busy or time.time() >= end:
            return busy
        time.sleep(0.5)


def run_server_thread(server, radio=None):
    def run():
        try:
            asyncio.run(server.serve())
        except Exception:
            logging.getLogger("andysdr").exception("server stopped")
            # no server means no way to use this copy - and its radio thread would keep the receiver locked
            # so that the copy that IS working cannot find it. Let go of the receiver and quit.
            try:
                if radio is not None:
                    radio.stop()
            finally:
                os._exit(1)
    t = threading.Thread(target=run, name="server", daemon=True)
    t.start()
    return t


def tk_control_window(url, settings, on_quit):
    """Small fallback window when the embedded browser (pywebview/WebView2) is unavailable."""
    import tkinter as tk
    root = tk.Tk()
    root.title(f"{APP_NAME} {VERSION}")
    root.configure(bg="#14171c")
    root.geometry("420x230")
    tk.Label(root, text="AndySDR", fg="#ffb000", bg="#14171c", font=("Segoe UI", 26, "bold")).pack(pady=(14, 0))
    tk.Label(root, text="Receiver server is running", fg="#cfd6df", bg="#14171c").pack()
    addrs = ", ".join(f"http://{a}:{settings['server_port']}" for a in lan_addresses()) or url
    tk.Label(root, text=f"Other PCs: {addrs}\nPassword: {settings['password']}", fg="#8fa0b3",
             bg="#14171c", justify="center").pack(pady=8)
    row = tk.Frame(root, bg="#14171c")
    row.pack(pady=6)
    tk.Button(row, text="Open AndySDR", width=16, command=lambda: webbrowser.open(url)).pack(side="left", padx=6)
    tk.Button(row, text="Quit", width=10, command=lambda: (on_quit(), root.destroy())).pack(side="left", padx=6)
    root.protocol("WM_DELETE_WINDOW", lambda: (on_quit(), root.destroy()))
    webbrowser.open(url)
    root.mainloop()


def remote_url(addr, port=8045):
    """"192.168.0.66", "Andy:8045" or "http://andy:8045/" -> "http://andy:8045/"."""
    a = (addr or "").strip()
    for pre in ("http://", "https://"):
        if a.lower().startswith(pre):
            a = a[len(pre):]
    a = a.strip("/")
    if not a:
        return None
    if ":" not in a:
        a = f"{a}:{port}"
    return f"http://{a}/"


def reachable(url, timeout=3.0):
    import socket
    from urllib.parse import urlparse
    u = urlparse(url)
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=timeout):
            return True
    except OSError:
        return False


def ask_address(last):
    """Small window asking which PC to connect to.  Returns the address typed, or None if closed."""
    import tkinter as tk
    from tkinter import simpledialog
    root = tk.Tk()
    root.withdraw()
    try:
        return simpledialog.askstring(f"{APP_NAME} - connect to another PC",
                                      "Address of the PC running AndySDR with the radios\n"
                                      "(shown in its Settings > Remote access, e.g. 192.168.0.66 or Andy):",
                                      initialvalue=last or "", parent=root)
    finally:
        root.destroy()


def run_client(addr, settings, log, browser=False):
    """The full AndySDR window, showing the AndySDR that runs on another PC - no radios are opened here."""
    from tkinter import messagebox
    while True:
        if not addr:
            addr = ask_address(settings.get("remote_last"))
            if not addr:
                return
        url = remote_url(addr)
        if url and reachable(url):
            break
        log.warning("cannot reach %s", url)
        try:
            messagebox.showwarning(APP_NAME, f"Cannot reach AndySDR at {url}\n\nCheck that AndySDR is running on that PC, "
                                             f"that both PCs are on the same network, and that its Windows network is set "
                                             f"to Private.")
        except Exception:
            pass
        addr = None
    settings["remote_last"] = addr
    settings.save()
    log.info("connecting to %s", url)
    if not browser:
        try:
            import webview
            webview.create_window(f"{APP_NAME} - {addr}", url, width=1360, height=900,
                                  min_size=(1000, 700), background_color="#101215")
            _start_webview(webview)
            return
        except Exception as e:
            log.warning("Embedded window unavailable (%s) - using browser", e)
    webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("--server", action="store_true", help="headless network server only")
    ap.add_argument("--browser", action="store_true", help="use the default web browser")
    ap.add_argument("--port", type=int, help="network port (default 8045)")
    ap.add_argument("--host", help="bind address (0.0.0.0 = whole network, 127.0.0.1 = this PC only)")
    ap.add_argument("--password", help="set the remote access password")
    ap.add_argument("--connect", nargs="?", const="", metavar="PC",
                    help="open the AndySDR running on another PC (e.g. 192.168.0.66 or Andy:8045); asks if left out")
    ap.add_argument("--apply-update", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--reset-usb", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.apply_update:                              # run by the elevated "AndySDR Update" scheduled task
        from .updater import apply_update
        sys.exit(apply_update())
    if args.reset_usb:                                 # run by the elevated "AndySDR Dongle Reset" scheduled task
        from .usbreset import run_task
        sys.exit(run_task())

    logfile = setup_logging()
    log = logging.getLogger("andysdr")
    if args.connect is None:
        from .updater import update_in_progress
        if update_in_progress(os.path.dirname(logfile)):
            # opening AndySDR while an update installs used to hang the installer; it starts AndySDR itself when done
            log.info("an update is being installed - not starting now (AndySDR opens by itself when it is done)")
            sys.exit(0)
    settings = Settings()
    if args.port:
        settings["server_port"] = args.port
    if args.host:
        settings["server_host"] = args.host
    if args.password:
        settings["password"] = args.password
    settings.save()
    log.info("%s %s starting. Data folder: %s", APP_NAME, VERSION, data_dir())
    if args.connect is not None:                      # a window onto another PC's AndySDR: no radios, no server here
        run_client(args.connect, settings, log, browser=args.browser)
        return

    if port_in_use(settings["server_port"], wait=6.0):              # a restart after an update gives the old copy a few seconds to go
        log.warning("AndySDR is already running on port %s - not starting a second copy", settings["server_port"])
        if not args.server:
            # bring the running window to the front; only when there is none (server-only / browser mode) open a tab
            shown = False
            try:
                import urllib.request
                with urllib.request.urlopen(f"http://127.0.0.1:{settings['server_port']}/_focus", timeout=3) as r:
                    shown = r.status == 200
            except Exception:                         # noqa: BLE001
                shown = False
            if not shown:
                webbrowser.open(f"http://127.0.0.1:{settings['server_port']}/")
        return

    # no other AndySDR is running (the port was free): anything still running from the decoders folder is left over from an
    # earlier run that ended badly - it would hold SatDump's files and stop the next update half way (21 Dec)
    childjob.sweep(os.path.join(app_dir(), "decoders"))
    autostart.sync(settings)        # keep Windows' sign-in start list agreeing with the setting
    try:
        from . import companion
        msg = companion.start(settings)          # BlueDV alongside AndySDR, when switched on in Settings
        if msg:
            log.info(msg)
    except Exception:
        log.exception("companion start")

    radio = Radio(settings)
    server = Server(radio, settings)
    radio.start()
    if settings.get("keepalive", True) and keepalive.start(sys.argv[1:]):
        log.info("keep-alive watcher started: AndySDR is started again by itself if it crashes")
    try:
        note = keepalive.take_note()
        if note:                                     # a crash an hour ago: say so once the screen is up
            log.warning("restarted after a crash: %s", note)
            threading.Timer(25.0, lambda: radio._health_alert("AndySDR restarted after a crash", note)).start()
    except Exception:                                # noqa: BLE001
        log.exception("keep-alive note")
    try:
        from . import updater
        half = updater.incomplete_install()
        if half:                                     # say so once the screen is up (an alert sent now would have no one to read it)
            log.warning("update incomplete: %s", half)
            threading.Timer(25.0, lambda: radio._health_alert("Update did not finish", half)).start()
    except Exception:                                # noqa: BLE001
        log.exception("install check")
    run_server_thread(server, radio)
    time.sleep(0.6)
    url = f"http://127.0.0.1:{settings['server_port']}/"

    def quit_all():
        keepalive.mark_clean()                   # quitting on purpose: the watcher must not start AndySDR again
        radio.stop()

    if args.server:
        print(f"{APP_NAME} server running. Open http://<this-pc>:{settings['server_port']} "
              f"from another computer. LAN addresses: {lan_addresses()}  Password: {settings['password']}")
        print(f"Log: {logfile}.  Ctrl+C to stop.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        quit_all()
        return

    if not args.browser:
        try:
            import webview  # pywebview -> Microsoft Edge WebView2 on Windows 10/11
            win = webview.create_window(f"{APP_NAME} {VERSION}", url, width=1360, height=900,
                                        min_size=(1000, 700), background_color="#101215")

            def _focus():
                try:
                    win.restore()                     # out of the taskbar if minimised
                except Exception:                     # noqa: BLE001
                    pass
                win.show()
                win.on_top = True                     # to the front, then back to normal stacking
                time.sleep(0.3)
                win.on_top = False
            server.on_focus = _focus

            def _save_as(folder, name):
                """Windows' Save As box from the desktop window; returns the chosen path, or None if cancelled."""
                kind = getattr(webview, "SAVE_DIALOG", None)
                if kind is None:
                    kind = webview.FileDialog.SAVE        # pywebview 6 renamed it
                got = win.create_file_dialog(kind, directory=folder, save_filename=name)
                if isinstance(got, (list, tuple)):
                    got = got[0] if got else None
                return got or None
            server.on_save_as = _save_as
            _start_webview(webview)
            quit_all()
            return
        except Exception as e:
            log.warning("Embedded window unavailable (%s) – using browser", e)
    try:
        tk_control_window(url, settings, quit_all)
    except Exception:
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            quit_all()


if __name__ == "__main__":
    main()
