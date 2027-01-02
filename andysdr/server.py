"""AndySDR network server: serves the GUI and streams spectrum + audio over WebSockets.

Pure Python standard library (asyncio) – no web framework needed.
Any PC/laptop/tablet on the network opens  http://<this-pc>:8045  and enters the password.
"""
import csv
import io
import asyncio
import base64
import hashlib
import ctypes
import hmac
import json
import logging
import mimetypes
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

from . import acarsinfo, autostart, capturemeta
from .receivers import fine_frame, tagged, STREAMS
from .alerts import Alerts, KINDS as ALERT_KINDS, clean_watch_list
from . import ntfy
from . import bmapi
from . import diagnose
from . import repeaters
from . import canvas
from .dsp import BANDWIDTHS
from .config import VERSION, data_dir, resource_dir
from .updater import Updater

log = logging.getLogger("andysdr.server")
from .quietlog import swallowed  # noqa: E402
from . import freedmr  # noqa: E402
WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LOCAL = {"127.0.0.1", "::1", "localhost"}


def lan_addresses():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def is_tailscale(ip):
    """Tailscale gives every device an address in 100.64.0.0/10 (100.64.x.x - 100.127.x.x)."""
    try:
        a, b = (int(x) for x in str(ip).split(".")[:2])
        return a == 100 and 64 <= b <= 127
    except ValueError:
        return False


def tailscale_addresses():
    return [i for i in lan_addresses() if is_tailscale(i)]



_URG = re.compile(r"\bdistress\b|\bmayday\b", re.I)
_PAN = re.compile(r"\burgency\b|\bpan[\s-]*pan\b", re.I)


def stdc_alert(m):
    """MAYDAY (distress) / PAN PAN (urgency) / "" for one STD-C message - the same rule the screen uses for red."""
    t = f"{m.get('to') or ''} {m.get('text') or ''}"
    return "MAYDAY" if _URG.search(t) else "PAN PAN" if _PAN.search(t) else ""


def stdc_xlsx(msgs, net="all"):
    """The L-band message list as an .xlsx: one row a message, oldest first, the message wrapped in a wide column,
    PAN PAN and MAYDAY rows in red, a frozen heading row with filter buttons."""
    from . import xlsx
    if net in ("safety", "fleet", "other"):
        msgs = [m for m in msgs if (m.get("net") if m.get("net") in ("safety", "fleet") else "other") == net]
    names = {"safety": "SafetyNET", "fleet": "FleetNET"}
    rows = []
    for m in sorted(msgs, key=lambda m: m.get("t") or 0):
        lt = time.localtime(m.get("t") or 0)
        text = re.sub(r"\r\n?", "\n", str(m.get("text") or "")).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        rows.append([time.strftime("%d/%m/%Y", lt), time.strftime("%H:%M:%S", lt), stdc_alert(m),
                     names.get(m.get("net"), "Other"), m.get("to") or "",
                     round((m.get("freq") or 0) / 1e6, 4) or None, m.get("sat") or "", m.get("who") or "", text])
    return xlsx.build(["Date", "Time", "Alert", "Network", "Priority · service · area", "Frequency MHz", "Satellite",
                       "Land earth station", "Message"], rows,
                      widths=[11, 9, 10, 11, 40, 13, 16, 30, 110], wrap={4, 7, 8},
                      row_style=lambda r: "urgent" if r[2] else "", sheet="L-band messages")

class Client:
    def __init__(self, reader, writer, peer):
        self.reader, self.writer, self.peer = reader, writer, peer
        self.q = asyncio.Queue(maxsize=120)
        self.authed = False
        self.alive = True
        self.audio = True
        self.fine = 0              # most bins this screen wants in a fine waterfall row (0 = an older screen, normal rows)
        self.view = None           # remaster: the receiver id this screen is watching (None = old screen, old frames)

    # Waterfall and spectrum frames are dropped once this many frames are waiting for a screen. They used to be dropped
    # only when the queue was full (120 frames): a screen that drew a little slower than the 20 rows a second it was
    # sent sat permanently ~3 s behind - the waterfall, the "tuned" readout and every status line lagging the VFO
    # (12 Dec, discone). A fresh picture a moment later is worth more than every picture late.
    LIVE_MAX = 6

    def push(self, item, droppable=True):
        if not self.authed or not self.alive:
            return
        if droppable and self.q.qsize() >= self.LIVE_MAX:
            self.dropped = getattr(self, "dropped", 0) + 1
            return
        if self.q.full():
            if droppable:
                return
            try:
                self.q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.q.put_nowait(item)


# ----------------------------------------------------------------------- trunking lists
# DSD-FME reads two CSVs when following a trunked system: a channel map, turning the channel numbers the control
# channel talks about into frequencies, and an optional list of talkgroup names. They are plain files in the data
# folder so they can also be edited outside AndySDR, or dropped in from RadioReference.
TRUNK_FILES = {
    "channels": ("trunk_channels.csv", "Channel,Frequency",
                 "One line per channel: the number the system uses, then the frequency in Hz or MHz. "
                 "Most DMR Tier III and Connect+ systems need this - the control channel talks in channel "
                 "numbers, not frequencies."),
    "groups": ("trunk_groups.csv", "Talkgroup,Name,Mode",
               "Optional: names for the talkgroups, so the log says who is talking rather than a number."),
}


def _trunk_path(which):
    name = TRUNK_FILES.get(which, TRUNK_FILES["channels"])[0]
    return os.path.join(data_dir(), name)


def _trunk_read(which):
    try:
        with open(_trunk_path(which), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return TRUNK_FILES.get(which, TRUNK_FILES["channels"])[1] + "\n"


def _trunk_write(which, text):
    """Save a trunking list. The heading line is kept whatever the user does, because DSD-FME skips it."""
    if which not in TRUNK_FILES:
        return False, "Unknown list"
    head = TRUNK_FILES[which][1]
    lines = [ln.rstrip() for ln in str(text or "").replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or "," not in lines[0] or lines[0].strip()[0].isdigit():
        lines.insert(0, head)                     # the first line is data, so it has lost its heading: put it back
    body = "\n".join(lines) + "\n"
    if len(body) > 400000:
        return False, "That list is too long"
    try:
        with open(_trunk_path(which), "w", encoding="utf-8") as fh:
            fh.write(body)
    except OSError as e:
        return False, f"Could not save: {e}"
    n = max(0, len(lines) - 1)
    return True, f"Saved {n} line{'' if n == 1 else 's'}. Restart the decoder to use it."


def _trunk_state(radio):
    rig = getattr(radio, "rigctl", None)
    out = {"rigctl": rig.status() if rig else None, "sub": None, "active": None}
    dec = getattr(radio, "decoders", None)
    if dec is not None:
        out["active"] = dec.active
        out["sub"] = getattr(dec, "sub", None)
    for key in TRUNK_FILES:
        txt = _trunk_read(key)
        out[key] = max(0, len([ln for ln in txt.splitlines() if ln.strip()]) - 1)
    return out


def downloads_dir():
    """The user's Downloads folder (follows Windows' own setting, e.g. when moved to OneDrive)."""
    if sys.platform.startswith("win"):
        try:
            class _GUID(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
            g = _GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            buf = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(buf)) == 0 and buf.value:
                path = buf.value
                ctypes.windll.ole32.CoTaskMemFree(buf)
                return path
        except Exception:
            swallowed(log, "server:151")
    return os.path.join(os.path.expanduser("~"), "Downloads")


def _diag_extra(radio=None):
    """Extra files for the diagnostics zip: what the decoders printed recently (it never reaches andysdr.log)."""
    try:
        from .decoders import RECENT, RECENT_DSD
        out = {"decoder-recent.txt": "\n".join(RECENT), "decoder-dsd.txt": "\n".join(RECENT_DSD)}
        if radio is not None:
            out["satellite-passes.jsonl"] = radio.passlog.text()
            if getattr(radio, "satrx", None) is not None:
                out["satellite-passes-rx2.jsonl"] = radio.satrx.passlog.text()
        return out
    except Exception:              # noqa: BLE001 - the zip must still be made
        return {}


def _finite(o):
    """Copy of o with every NaN / infinity turned into None (JSON cannot carry them and a browser refuses the whole message)."""
    if isinstance(o, float):
        return o if o == o and o not in (float("inf"), float("-inf")) else None
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    return o


def _dumps(o):
    """json.dumps that never writes NaN / Infinity (invalid JSON): the cheap strict dump first, the clean copy only if needed."""
    try:
        return json.dumps(o, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(o))


class Server:
    def __init__(self, radio, settings):
        self.radio = radio
        self.s = settings
        self.clients = set()
        self.loop = None
        self.web = os.path.join(resource_dir(), "web")
        self.images = os.path.join(data_dir(), "images")
        self.fail_times = {}
        radio.add_listener(self._from_radio)
        self.updater = Updater(settings, self._from_radio, shutdown=radio.stop)
        self._install_asked = False                  # you pressed install: wait for the radio only, not for you to be idle
        self.updater.on_ready = self._update_ready
        self.alerts = Alerts(settings, on_add=self._alert_added)
        self.ntfy = ntfy.Ntfy(settings)
        self.bmapi = bmapi.BmApi(settings)
        self._last_check = None

    # ---------------------------------------------------------------- radio -> clients
    def _install_blocker(self):
        """Why installing now would spoil something (see Scheduler.install_blocker), or None."""
        r = self.radio
        job = getattr(r, "job", None)
        if job:
            return f"\"{job.get('name') or 'a scheduled job'}\" is running"
        if getattr(r, "rec", None):
            return "a sound recording is running"
        rx3 = getattr(r, "rx3", None)
        if rx3 is not None and getattr(rx3, "rec", None):
            return "Receiver 3 is recording"
        sch = getattr(r, "scheduler", None)
        try:
            return sch.install_blocker() if sch is not None else None
        except Exception:                            # noqa: BLE001
            log.debug("install blocker", exc_info=True)
            return None

    UPDATE_IDLE_S = 300            # an update that installs by itself waits until the radio has not been touched for this long

    def _update_ready(self):
        """A new version has been downloaded: install it by itself when the radio is free (Settings > Updates)."""
        if self.updater.auto_ok():
            log.info("update ready - it installs by itself once the radio is free")
            self._install_when_free()

    def _in_use(self):
        """Somebody touched the radio in the last few minutes (the main one or the discone)."""
        r = self.radio
        last = max(float(getattr(r, "last_user", 0) or 0), float(getattr(getattr(r, "rx3", None), "touched", 0) or 0))
        return time.time() - last < self.UPDATE_IDLE_S

    def _install_when_free(self, asked=False):
        """One waiting thread: installs the downloaded update once nothing is recording or due.  You pressed the button (asked):
        gives up after 6 h.  By itself: also waits until nobody is using the radio, for as long as it takes."""
        self._install_asked = self._install_asked or asked
        if getattr(self, "_install_wait", None) and self._install_wait.is_alive():
            return
        def run():
            end = time.time() + 6 * 3600
            while True:
                time.sleep(20)
                if self.updater.state != "ready":
                    self._install_asked = False
                    return
                if self._install_asked and time.time() > end:
                    self._install_asked = False
                    return
                if not self._install_asked and not self.updater.auto_ok():
                    return                           # switched off or skipped meanwhile
                if self._install_blocker() or (not self._install_asked and self._in_use()):
                    continue
                log.info("radio free - installing the waiting update")
                try:
                    self.updater.install() if self._install_asked else self.updater.install_by_itself()
                except Exception:                    # noqa: BLE001
                    log.exception("waiting update install")
                return
        self._install_wait = threading.Thread(target=run, name="update-wait", daemon=True)
        self._install_wait.start()

    def _discone_listening(self):
        """A screen is viewing the discone with its sound on."""
        return any(c.view == "discone" and c.audio for c in list(self.clients))

    def _hook_rx3_audio(self, r):
        rx = getattr(r, "rx3", None)
        if rx is not None and getattr(rx, "listeners_fn", None) is None:
            rx.listeners_fn = self._discone_listening

    def _from_radio(self, kind, payload):
        if kind == "hf_report":                       # the daily HF report is ready: a short summary goes to the phone
            try:
                from . import hfreport
                if (self.s.get("hf_daily") or {}).get("push", True):
                    self.ntfy.send({"kind": "hfreport", "title": "AndySDR HF report", "text": hfreport.summary_text(payload)})
            except Exception:                         # noqa: BLE001
                log.exception("hf report push")
        try:
            self.alerts.feed(kind, payload)       # the few events worth a notification on the tablet app
        except Exception:
            log.exception("alert feed")
        if self.loop is None:
            return
        try:
            self.loop.call_soon_threadsafe(self._broadcast, kind, payload)
        except RuntimeError:                 # the server loop has stopped: stop sending (and stop flooding the log)
            self.loop = None

    def _alert_added(self, item):
        """A watch-list hit also pops up on every PC / tablet screen that has AndySDR open (the rest are for the phone app)."""
        self.ntfy.send(item)                       # and goes to the phone through ntfy when that is switched on
        if item.get("kind") != "watch" or self.loop is None:
            return
        try:
            self.loop.call_soon_threadsafe(self._broadcast, "watch_alert", item)
        except RuntimeError:
            self.loop = None

    def _fine_views(self, r):
        """Tell the radio which receivers have a screen on the fine waterfall, so nobody works it out for nothing."""
        r.fine_views = frozenset((c.view or "lband") for c in self.clients if c.fine)

    def _broadcast(self, kind, payload):
        if isinstance(payload, dict) and payload.get("fine") and kind in STREAMS:
            rid, rows = STREAMS[kind][0], {}
            sent = [c for c in self.clients if getattr(c, "fine", 0) and (c.view or "lband") == rid]
            for c in sent:
                if c.fine not in rows:             # screens that asked for the same detail share one frame
                    rows[c.fine] = _ws_frame(fine_frame(rid, payload, c.fine), 2)
                c.push(rows[c.fine])
        else:
            sent = []
        t = tagged(kind, payload)
        if t is not None:                          # new screens: only the receiver they are viewing, one format
            rid, what, raw = t
            frame = None
            for c in self.clients:
                if c.view == rid and c not in sent and (what == "spec" or c.audio):
                    frame = frame or _ws_frame(raw, 2)
                    c.push(frame, droppable=(what == "spec"))
        if kind in STREAMS:                        # old screens keep their old frames
            old = [c for c in self.clients if c.view is None and c not in sent]
            if old:
                self._broadcast_old(kind, payload, old)
            return
        self._broadcast_old(kind, payload, self.clients)

    def _broadcast_old(self, kind, payload, targets):
        if kind == "spectrum":
            hdr = struct.pack("<Bddd", 1, payload["center"], payload["fs"], payload["freq"])
            frame = _ws_frame(hdr + payload["data"], 2)
            for c in targets:
                c.push(frame)
        elif kind == "satspec":
            hdr = struct.pack("<Bddd", 3, payload["center"], payload["fs"], payload["freq"])
            frame = _ws_frame(hdr + payload["data"], 2)
            for c in targets:
                c.push(frame, droppable=True)
        elif kind == "audio":
            frame = _ws_frame(b"\x02" + payload, 2)
            for c in targets:
                if c.audio:
                    c.push(frame)
        elif kind == "spectrum3":
            hdr = struct.pack("<Bddd", 4, payload["center"], payload["fs"], payload["freq"])
            frame = _ws_frame(hdr + payload["data"], 2)
            for c in targets:
                c.push(frame, droppable=True)
        elif kind in ("spectrum4", "spectrum5"):
            return                                 # Receivers 4 and 5: the waterfall only goes to screens that tag streams
        elif kind == "audio3":
            frame = _ws_frame(b"\x05" + payload, 2)
            for c in targets:
                c.push(frame)
        else:
            if kind == "state":
                payload = dict(payload, listeners=len(self.clients))
            frame = _ws_frame(_dumps({"type": kind, "data": payload}).encode(), 1)
            for c in targets:
                c.push(frame, droppable=(kind in ("state", "rx3_level", "adsb", "ais", "meshsdr", "update_progress", "bias", "gps", "datalink_status", "satrx_live", "space_live", "packets_live", "aprs", "rt950")))

    # ---------------------------------------------------------------- HTTP
    async def handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        ip = peer[0] if peer else "?"
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        except Exception:
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            writer.close()
            return
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        url = urllib.parse.urlparse(target)
        path = urllib.parse.unquote(url.path)
        query = urllib.parse.parse_qs(url.query)

        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            await self._websocket(reader, writer, headers, ip)
            return
        if path == "/_focus" and self._is_local(ip):
            # a second copy of AndySDR started on this PC: bring the open window to the front instead of opening a
            # browser tab each time (8 Dec: six clicks on the icon opened six tabs). This PC only; changes nothing else.
            ok = False
            try:
                fn = getattr(self, "on_focus", None)
                if fn:
                    fn(); ok = True
            except Exception:                         # noqa: BLE001
                log.exception("focus window")
            await self._send(writer, 200 if ok else 404, b"ok" if ok else b"no window", "text/plain")
            return
        if path == "/andysdr.json":
            # who-am-I card for the Android app's "Find my radio" scan: name, version and port only
            # (nothing secret, so it needs no password; the radio itself stays behind the password)
            info = {"app": "AndySDR", "version": VERSION, "host": socket.gethostname(),
                    "port": int(self.s["server_port"])}
            await self._send(writer, 200, json.dumps(info).encode(), "application/json",
                             extra={"Cache-Control": "no-store"})
            return
        if path.startswith(("/images/", "/recordings/", "/space/", "/api/")):
            if not self._token_ok(ip, (query.get("token") or [""])[0]):
                await self._send(writer, 403, b"Password required", "text/plain")
                return
        if path == "/api/alerts":                     # polled by the Android app's background service
            try:
                since = int((query.get("since") or ["-1"])[0])
            except ValueError:
                since = -1
            await self._send(writer, 200, _dumps(self.alerts.since(since)).encode(), "application/json",
                             extra={"Cache-Control": "no-store"})
            return
        if path == "/api/replay.wav":
            try:
                secs = float((query.get("secs") or ["30"])[0])
            except ValueError:
                secs = 30
            data = self.radio.replay_wav(secs)
            if not data:
                await self._send(writer, 404, b"Nothing heard in that time", "text/plain")
            else:
                await self._send(writer, 200, data, "audio/wav", extra={"Cache-Control": "no-store"})
            return
        if path == "/api/survey.csv":                 # a saved band survey report
            name = os.path.basename((query.get("name") or [""])[0])
            p = os.path.join(data_dir(), "surveys", name)
            if not name.endswith(".csv") or not os.path.isfile(p):
                await self._send(writer, 404, b"No such survey", "text/plain")
            else:
                with open(p, "rb") as f:
                    data = f.read()
                await self._send(writer, 200, data, "text/csv", extra={"Content-Disposition": f'attachment; filename="{name}"'})
            return
        if path == "/api/hfreport":                   # a saved daily HF report (html page or csv file)
            base = os.path.basename((query.get("name") or [""])[0])
            ext = (query.get("type") or ["html"])[0]
            p = os.path.join(data_dir(), "surveys", "hf", base + (".csv" if ext == "csv" else ".html"))
            if not base.startswith("hf_report_") or not os.path.isfile(p):
                await self._send(writer, 404, b"No such report", "text/plain")
            else:
                with open(p, "rb") as f:
                    data = f.read()
                if ext == "csv":
                    await self._send(writer, 200, data, "text/csv", extra={"Content-Disposition": f'attachment; filename="{base}.csv"'})
                else:
                    await self._send(writer, 200, data, "text/html; charset=utf-8")
            return
        if path == "/api/tm.wav":                     # Time machine: one recent call
            p = self.radio.tm.path((query.get("id") or [""])[0])
            if not p:
                await self._send(writer, 404, b"That call is no longer kept", "text/plain")
            else:
                with open(p, "rb") as f:
                    data = f.read()
                await self._send(writer, 200, data, "audio/wav", extra={"Cache-Control": "no-store"})
            return
        if path == "/api/stdc.xlsx":                  # L-band ship messages as a readable Excel sheet
            net = (query.get("net") or ["all"])[0]
            data = stdc_xlsx(list(getattr(self.radio.decoders, "stdc_recent", [])), net)
            await self._send(writer, 200, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             extra={"Content-Disposition": f'attachment; filename="andysdr_lband_{time.strftime("%Y%m%d_%H%M")}.xlsx"'})
            return
        if path == "/api/messages.csv":               # Message history search, as a spreadsheet
            rows = self.radio.msgdb.search((query.get("q") or [""])[0], (query.get("kind") or [""])[0],
                                           float((query.get("days") or ["7"])[0] or 7), 5000) if self.radio.msgdb else []
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["date", "time", "type", "frequency MHz", "from", "to", "message"])
            for r_ in rows:
                lt = time.localtime(r_["ts"])
                w.writerow([time.strftime("%Y-%m-%d", lt), time.strftime("%H:%M:%S", lt), r_["label"],
                            f"{r_['freq'] / 1e6:.4f}" if r_["freq"] else "", r_["who"], r_["to"], r_["text"]])
            await self._send(writer, 200, buf.getvalue().encode("utf-8-sig"), "text/csv",
                             extra={"Content-Disposition": 'attachment; filename="andysdr_messages.csv"'})
            return
        if path == "/api/export.csv":
            data = self.radio.memory.export_csv().encode("utf-8-sig")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": 'attachment; filename="andysdr_memory.csv"'})
            return
        if path == "/api/chirp.csv":
            from . import chirpcsv
            data = chirpcsv.export(self.radio.memory.data).encode("utf-8")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": 'attachment; filename="andysdr_handheld_chirp.csv"'})
            return
        if path == "/api/pager.csv":
            data = self.radio.pager.export_csv().encode("utf-8-sig")
            fname = time.strftime("andysdr_pager_%Y%m%d_%H%M.csv")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": f'attachment; filename="{fname}"'})
            return
        if path == "/api/heard.csv":
            data = self.radio.lastheard.export_csv().encode("utf-8-sig")
            fname = time.strftime("andysdr_lastheard_%Y%m%d_%H%M.csv")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": f'attachment; filename="{fname}"'})
            return
        if path == "/api/ism.csv":
            data = self.radio.ism.export_csv().encode("utf-8-sig")
            fname = time.strftime("andysdr_sensors_%Y%m%d_%H%M.csv")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": f'attachment; filename="{fname}"'})
            return
        if path in ("/api/acars.csv", "/api/sondes.csv"):
            which = "acars" if "acars" in path else "sondes"
            data = self.radio.datalink.export_csv(which).encode("utf-8-sig")
            fname = time.strftime(f"andysdr_{which}_%Y%m%d_%H%M.csv")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": f'attachment; filename="{fname}"'})
            return
        if path == "/api/diagnostics.zip":
            rep = self._last_check if (self._last_check and time.time() - self._last_check["when"] < 120) else None
            if rep is None:
                rep = await asyncio.get_running_loop().run_in_executor(None, self._run_checks)
            data = await asyncio.get_running_loop().run_in_executor(
                None, lambda: diagnose.build_zip(rep, self.s.data, extra=_diag_extra(self.radio)))
            fname = time.strftime("AndySDR-diagnostics-%Y%m%d-%H%M.zip")
            await self._send(writer, 200, data, "application/zip",
                             extra={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"})
            return
        if path == "/api/adsb.csv":
            data = self.radio.adsb.tracker.export_csv(time.time()).encode("utf-8-sig")
            fname = time.strftime("andysdr_aircraft_%Y%m%d_%H%M.csv")
            await self._send(writer, 200, data, "text/csv",
                             extra={"Content-Disposition": f'attachment; filename="{fname}"'})
            return
        if path == "/api/aircraft.json":              # same layout as dump1090 / readsb
            data = json.dumps(self.radio.adsb.tracker.aircraft_json(time.time())).encode()
            await self._send(writer, 200, data, "application/json")
            return
        if path.startswith("/images/"):
            await self._file(writer, self.images, path[len("/images/"):])
            return
        if path == "/space/canvas_readings.csv":      # made from the packets kept, so the ones received before it could be read are in it too
            try:
                data = await asyncio.get_running_loop().run_in_executor(None, canvas.readings_csv, os.path.join(data_dir(), "space", "canvas_packets.csv"))
                await self._send(writer, 200, ("\ufeff" + data).encode("utf-8"), "text/csv", extra={"Content-Disposition": 'attachment; filename="canvas_readings.csv"'})
            except OSError:
                await self._send(writer, 404, b"Not found", "text/plain")
            return
        if path.startswith("/space/") and path.endswith(".csv"):      # satellite readings as spreadsheets
            await self._stream_file(writer, os.path.join(data_dir(), "space"), path[len("/space/"):])
            return
        if path.startswith("/recordings/"):
            await self._stream_file(writer, os.path.join(data_dir(), "recordings"), path[len("/recordings/"):])
            return
        if path in ("/", ""):
            path = "/index.html"
        await self._file(writer, self.web, path.lstrip("/"))

    async def _file(self, writer, root, rel):
        full = os.path.realpath(os.path.join(root, rel))
        if not full.startswith(os.path.realpath(root)) or not os.path.isfile(full):
            await self._send(writer, 404, b"Not found", "text/plain")
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            ctype = "application/javascript"
        with open(full, "rb") as f:
            data = f.read()
        await self._send(writer, 200, data, ctype)

    async def _stream_file(self, writer, root, rel):
        """Send a (possibly large) file in pieces - recordings can be hundreds of MB."""
        full = os.path.realpath(os.path.join(root, rel))
        if not full.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(full):
            await self._send(writer, 404, b"Not found", "text/plain")
            return
        size = os.path.getsize(full)
        ctype = "audio/wav" if full.lower().endswith(".wav") else (mimetypes.guess_type(full)[0] or "application/octet-stream")
        head = (f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nContent-Length: {size}\r\n"
                "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode()
        try:
            writer.write(head)
            left = size
            with open(full, "rb") as f:
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                    writer.write(chunk)
                    await writer.drain()
        except Exception:
            swallowed(log, "server:399")
        writer.close()

    async def _send(self, writer, code, body, ctype, extra=None):
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found"}.get(code, "OK")
        h = [f"HTTP/1.1 {code} {reason}", f"Content-Type: {ctype}", f"Content-Length: {len(body)}",
             "Cache-Control: no-cache", "Connection: close"]
        for k, v in (extra or {}).items():
            h.append(f"{k}: {v}")
        writer.write(("\r\n".join(h) + "\r\n\r\n").encode() + body)
        try:
            await writer.drain()
        except Exception:
            swallowed(log, "server:412")
        writer.close()

    def _is_local(self, ip):
        return ip in LOCAL or ip.startswith("127.") or ip == "::ffff:127.0.0.1"

    def _token_ok(self, ip, token):
        if self._is_local(ip) and not self.s["require_password_local"]:
            return True
        return hmac.compare_digest(str(token or ""), str(self.s["password"]))

    # ---------------------------------------------------------------- WebSocket
    async def _websocket(self, reader, writer, headers, ip):
        key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1(key.encode() + WS_GUID).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n").encode())
        await writer.drain()
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        c = Client(reader, writer, ip)
        self.clients.add(c)
        sender = asyncio.ensure_future(self._sender(c))
        try:
            if self._token_ok(ip, None):
                await self._welcome(c)
            else:
                writer.write(_ws_frame(json.dumps({"type": "auth_required"}).encode(), 1))
                await writer.drain()
            while c.alive:
                op, data = await _ws_read(reader)
                if op is None or op == 8:
                    break
                if op == 9:
                    writer.write(_ws_frame(data, 10))
                    continue
                if op != 1:
                    continue
                try:
                    msg = json.loads(data.decode("utf-8"))
                except ValueError:
                    continue
                if not c.authed:
                    if msg.get("cmd") == "auth":
                        last = self.fail_times.get(ip, 0)
                        if time.time() - last < 2:
                            await asyncio.sleep(2)
                        if self._token_ok(ip, msg.get("password")):
                            await self._welcome(c, token=msg.get("password"))
                        else:
                            self.fail_times[ip] = time.time()
                            writer.write(_ws_frame(json.dumps({"type": "auth_failed"}).encode(), 1))
                            await writer.drain()
                    continue
                await self._command(c, msg)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            log.exception("websocket")
        finally:
            c.alive = False
            self.clients.discard(c)
            self._fine_views(self.radio)
            sender.cancel()
            try:
                writer.close()
            except Exception:
                swallowed(log, "server:482")
            self._broadcast("state", self.radio.state())

    async def _sender(self, c):
        try:
            while c.alive:
                frame = await c.q.get()
                c.writer.write(frame)
                await c.writer.drain()
        except Exception:
            c.alive = False

    async def _welcome(self, c, token=None):
        c.authed = True
        r = self.radio
        hello = {
            "version": VERSION, "local": self._is_local(c.peer), "token": token or "",
            "state": r.state(), "memory": r.memory.all(),
            "devices": [{"key": d.key, "label": d.label, "kind": d.kind} for d in r.dev_list],
            "device": r.device_info(), "bias": r.bias_snapshot(), "gps": r.gps.snapshot(with_ports=True), "decoders": r.decoders.available(),
            "activity": sorted(r.activity.values(), key=lambda x: -x["count"])[:300],
            "images": self._images(),
            "schedule": r.scheduler.status(),
            "mesh": r.mesh.snapshot(), "mesh_history": r.mesh.history[-1500:],
            "meshsdr": r.meshsdr.snapshot(),
            "ism": r.ism.snapshot(),
            "pager": r.pager.snapshot(),
            "datalink": r.datalink.snapshot(),
            "hfdl_log": list(getattr(r.decoders, "hfdl_log", []))[-100:],
            "rtty_log": list(getattr(r.decoders, "rtty_log", []))[-200:],
            "lastheard": r.lastheard.snapshot(), "dmrdb": r.dmrdb.status(), "repeaters": r.repeaters.status(),
            "adsb": r.adsb.snapshot(),
            "zombie": r.zombies.status(),
            "aprs": r.aprs.snapshot(), "rt950": r.rt950.status(),
            "ais": {"ships": r.ais.snapshot(), "stats": r.ais.stats(), "active": _ais_src(r) is not None, "src": _ais_src(r), "rx": "dongle" if r.s.get("rsp2_hf_only") else (r.s.get("ais_rx") or "rsp2")},
            "ft8": r.decoders.ft8_history[-300:],
            "stdc": list(getattr(r.decoders, "stdc_recent", [])),
            "morse": {"text": r.decoders.morse_text[-2000:], "status": r.decoders.morse_status,
                      "stations": r.decoders.cwlog.view() if getattr(r.decoders, "cwlog", None) else []},
            "bandwidths": {k: [[hz, lab] for hz, lab in v] for k, v in BANDWIDTHS.items()},
            "update": self.updater.status(),
            "settings": {k: self.s[k] for k in ("scan_delay", "scan_dwell", "search_threshold_db",
                                                 "server_port", "require_password_local",
                                                 "deemphasis_us", "theme",
                                                 "update_check", "update_auto_download", "update_auto_install", "hidden_buttons", "tidy_min_fill", "lrpt_fill_wide",
                                                 "alert_pager", "alert_emergency", "alert_priority", "alert_capture", "alert_watch", "alert_pass", "alert_health",
                                                 "watch_list", "dmr_db_auto", "start_with_windows",
                                                 "ntfy_enabled", "ntfy_topic", "ntfy_server",
                                                 "bm_host", "bm_port", "bm_id", "bm_callsign", "bm_device_id",
                                                 "start_bluedv", "bluedv_path", "hotspot_modem_port", "hotspot_rf_level",
                                                 "hotspot_tx_offset", "hotspot_rx_offset", "freedmr_tgs", "ism_pins", "after_job", "park_freq", "adsb_rx")}
                         | {"bm_password_set": bool(self.s.get("bm_password")), "bm_api_key_set": bool(self.s.get("bm_api_key"))},
            "autostart": autostart.status(),
            "gaincal": r.gaincal_saved(),
            "server": {"addresses": [i for i in lan_addresses() if not is_tailscale(i)], "tailscale": tailscale_addresses(),
                       "port": self.s["server_port"],
                       "password": self.s["password"] if self._is_local(c.peer) else "",
                       "host": socket.gethostname()},
        }
        c.push(_ws_frame(json.dumps({"type": "hello", "data": hello}).encode(), 1), droppable=False)
        nd = getattr(getattr(r, "decoders", None), "netdmr", None)
        if nd is not None:             # a page opened while the dongle hotspot is running: show its state straight away
            try:
                c.push(_ws_frame(json.dumps({"type": "bm_status", "data": nd.status()}).encode(), 1), droppable=False)
            except Exception:      # noqa: BLE001
                swallowed(log, "server:bm_status")

    def _freedmr_relogin(self, r):
        """A FreeDMR talkgroup change takes effect at login: log in again once the changes stop (several in a row,
        e.g. "Only this", give one new login)."""
        h = getattr(self, "_fd_timer", None)
        if h is not None:
            h.cancel()

        def go():
            self._fd_timer = None
            dm = getattr(r, "decoders", None)
            if dm is not None and getattr(dm, "netdmr", None) is not None:
                r.set_decoder("dsd", "bm")
        self._fd_timer = asyncio.get_running_loop().call_later(2.5, go)

    def _images(self):
        """Newest 3000 pictures, each with satellite / station name, frequency and time."""
        out = []
        for root, _, files in os.walk(self.images):
            for f in files:
                if f.lower().endswith((".png", ".jpg")):
                    full = os.path.join(root, f)
                    out.append((os.path.getmtime(full), os.path.relpath(full, self.images).replace("\\", "/"),
                                os.path.getsize(full)))
        ents = capturemeta.entries()
        return [capturemeta.describe(rel, mt, sz, ents) for mt, rel, sz in sorted(out, reverse=True)[:3000]]

    def _recordings(self):
        """Sound recordings (and Meteor IQ recordings), newest first."""
        folder = os.path.join(data_dir(), "recordings")
        out = []
        try:
            names = os.listdir(folder)
        except OSError:
            names = []
        for f in names:
            full = os.path.join(folder, f)
            if f.lower().endswith(".wav") and os.path.isfile(full):
                out.append((os.path.getmtime(full), f, os.path.getsize(full)))
        ents = capturemeta.entries()
        res = []
        for mt, f, sz in sorted(out, reverse=True)[:200]:
            d = capturemeta.describe(f, mt, sz, ents)
            d["iq"] = f.startswith(("lrpt_", "ao73_"))   # raw baseband (240 kS/s for SatDump; an AO-73 pass that gave nothing) - not listenable
            if d["iq"]:
                d["name"] += " (raw IQ)"
            res.append(d)
        return res

    def _delete_capture(self, c, kind, rel):
        """Delete one picture or recording (the person pressed Delete and confirmed)."""
        root = {"images": self.images, "recordings": os.path.join(data_dir(), "recordings")}.get(kind)
        if not root:
            return
        src = os.path.realpath(os.path.join(root, str(rel or "")))
        if not src.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(src):
            self._reply(c, "event", {"level": "warn", "text": "That file no longer exists"})
        else:
            try:
                os.remove(src)
                self._reply(c, "event", {"level": "info", "text": f"Deleted {os.path.basename(src)}"})
            except OSError as e:
                self._reply(c, "event", {"level": "warn", "text": f"Could not delete: {e}"})
        if kind == "images":
            self._reply(c, "images", self._images())
        else:
            self._reply(c, "recordings", self._recordings())

    def _save_download(self, c, kind, rel, name):
        """Copy a picture / recording into the Downloads folder of the PC AndySDR runs on (the desktop window
        cannot do browser downloads; remote browsers use their own normal download instead)."""
        root = {"images": self.images, "recordings": os.path.join(data_dir(), "recordings")}.get(kind)
        if not root or not self._is_local(c.peer):
            return
        src = os.path.realpath(os.path.join(root, str(rel or "")))
        if not src.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(src):
            self._reply(c, "event", {"level": "warn", "text": "That file no longer exists"})
            return
        fname = re.sub(r'[\\/:*?"<>|]+', "_", os.path.basename(str(name or "")) or os.path.basename(src))
        dest_dir = downloads_dir()

        def run():
            try:
                os.makedirs(dest_dir, exist_ok=True)
                base, ext = os.path.splitext(fname)
                dest, n = os.path.join(dest_dir, fname), 1
                while os.path.exists(dest):
                    n += 1
                    dest = os.path.join(dest_dir, f"{base} ({n}){ext}")
                shutil.copy2(src, dest)
                text, lvl = f"Saved to your Downloads folder: {os.path.basename(dest)}", "info"
            except Exception as e:
                text, lvl = f"Could not save the file: {e}", "warn"
            self.loop.call_soon_threadsafe(self._reply, c, "event", {"level": lvl, "text": text})
        threading.Thread(target=run, name="save-download", daemon=True).start()

    def _save_as(self, c, name, text=None, url=None):
        """Export on the PC AndySDR runs on: the desktop window cannot do browser downloads, so show Windows' own
        Save As box (starting in Downloads) and write the file where the user chooses. `text` is the file's content
        from the screen; `url` is one of AndySDR's own /api/... exports, fetched from this same server. Without a
        desktop window (--browser) it goes to Downloads. Remote browsers and phones use their normal download."""
        if not self._is_local(c.peer):
            return
        fname = re.sub(r'[\\/:*?"<>|]+', "_", os.path.basename(str(name or "")) or "andysdr_export.csv")
        url = str(url or "")
        if text is None and not (url.startswith("/api/") and ".." not in url):
            return
        port = int(self.s["server_port"])

        def run():
            try:
                if text is not None:
                    data = str(text).encode("utf-8-sig") if not str(text).startswith("\ufeff") else str(text).encode("utf-8")
                else:
                    import urllib.request
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{url}", timeout=30) as r:
                        data = r.read()
                ask = getattr(self, "on_save_as", None)
                dest = None
                if ask:
                    try:
                        dest = ask(downloads_dir(), fname)    # None = cancelled
                    except Exception:                 # noqa: BLE001 - the box could not be shown: Downloads instead
                        log.exception("save as box")
                        ask = None
                    else:
                        if not dest:
                            return
                        if not os.path.splitext(dest)[1]:
                            dest += os.path.splitext(fname)[1]
                if not ask:
                    os.makedirs(downloads_dir(), exist_ok=True)
                    base, ext = os.path.splitext(fname)
                    dest, n = os.path.join(downloads_dir(), fname), 1
                    while os.path.exists(dest):
                        n += 1
                        dest = os.path.join(downloads_dir(), f"{base} ({n}){ext}")
                with open(dest, "wb") as f:
                    f.write(data)
                out, lvl = f"Saved: {dest}", "info"
            except Exception as e:                    # noqa: BLE001
                log.exception("save as")
                out, lvl = f"Could not save the file: {e}", "warn"
            self.loop.call_soon_threadsafe(self._reply, c, "event", {"level": lvl, "text": out})
        threading.Thread(target=run, name="save-as", daemon=True).start()

    def _open_folder(self, c, which):
        """Open the images or recordings folder in the file manager - only on the radio PC itself."""
        sub = {"images": "images", "recordings": "recordings"}.get(which)
        if not sub:
            return
        folder = os.path.join(data_dir(), sub)
        os.makedirs(folder, exist_ok=True)
        if not self._is_local(c.peer):
            if sub == "recordings":
                self._reply(c, "event", {"level": "info",
                            "text": "Recordings are saved on the radio PC in " + folder})
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(folder)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as e:
            self._reply(c, "event", {"level": "warn", "text": f"Could not open {folder}: {e}"})

    @staticmethod
    def _space_status(r, sid="ao73"):
        """AO-73's readings or CANVAS's packets, and when it comes over next."""
        d = (r.space if sid == "ao73" else r.packets).status()
        sats = r.scheduler.sats
        try:
            sats.refresh_tles()
            now = time.time()
            d["enabled"] = sats.cfg()[sid]["enabled"]
            d["next"] = [{"aos": p["aos"], "los": p["los"], "max_el": round(p["max_el"])} for p in sats.passes(sid, now) if p["los"] > now][:6]
            d["observer"] = bool(sats.observer())
        except Exception:                                # noqa: BLE001
            swallowed(log, "server:space")
        return d

    def _run_checks(self):
        rep = diagnose.run_checks(self.radio, self.s, lan_addresses(), upd=self.updater, dmr=self.radio.dmrdb)
        self._last_check = rep
        return rep

    def _reply(self, c, kind, data):
        c.push(_ws_frame(json.dumps({"type": kind, "data": data}).encode(), 1), droppable=False)

    @staticmethod
    def _geo_look(r, extra_lon=None):
        """Where to point a fixed antenna at each geostationary satellite, from the saved position."""
        from .lookangle import geo_table
        obs = r.scheduler.sats.observer()
        if not obs:
            return {"error": "Enter your position first (My position, above)."}
        try:
            lon = None if extra_lon in (None, "") else float(extra_lon)
            if lon is not None and not -180.0 <= lon <= 180.0:
                raise ValueError
        except (TypeError, ValueError):
            return {"error": "That longitude was not understood - use degrees, east positive (west negative)."}
        return {"observer": [obs[0], obs[1]], "rows": geo_table(obs[0], obs[1], obs[2], lon)}

    async def _command(self, c, m):
        r = self.radio
        cmd = m.get("cmd")
        if cmd in ("tune", "gain", "decoder", "scan", "search", "adsb_start", "adsb_stop", "mode", "squelch", "step"):
            r.last_user = time.time()          # someone is using the radio (after a job it goes back to what they had)
        try:
            if cmd == "tune":
                log.info("tune %s MHz %s  (asked by %s)", int(m["freq"]) / 1e6, m.get("mode") or "", c.peer or "?")
                r.set_frequency(int(m["freq"]), m.get("mode"))
            elif cmd == "step":
                log.info("step %+d  (asked by %s)", int(m.get("dir", 1)), c.peer or "?")
                r.step(int(m.get("dir", 1)))
            elif cmd == "mode":
                r.set_mode(m["mode"])
            elif cmd == "bandwidth":
                r.set_bandwidth(int(m.get("bw") or 0), bool(m.get("auto")))
            elif cmd == "gain":
                r.set_gain(float(m["value"]))
            elif cmd == "agc":
                r.set_agc(bool(m["on"]))
            elif cmd == "squelch":
                r.set_squelch(float(m["value"]))
            elif cmd == "stepsize":
                r.set_step(int(m["hz"]))
            elif cmd == "scan":
                r.start_scan()
            elif cmd == "search":
                r.start_search(m.get("start"), m.get("stop"), m.get("step"), m.get("mode"),
                               m.get("search_mode"), m.get("duration"))
            elif cmd == "survey_plan":
                r.plan_survey(m.get("plan"))
            elif cmd == "hf_daily":                      # the daily HF survey: on/off, report time
                r.set_hf_daily(m.get("cfg") or {})
            elif cmd == "navtex_auto":                   # listen to NAVTEX by itself when the HF survey hears it
                r.set_navtex_auto(bool(m.get("on")))
            elif cmd == "hf_report":                     # make the HF report now (the survey keeps running)
                r.call(lambda: r.hf_report(final=True))
            elif cmd == "manual":
                r.stop_scan()
            elif cmd == "recall":
                r.recall(m["bank"], m["ch"])
            elif cmd == "store":
                fr = m.get("freq")
                r.store(int(m["bank"]), m.get("ch"), m.get("name", ""),
                        freq=int(fr) if fr and 1e5 <= float(fr) <= 2e9 else None,
                        mode=str(m.get("mode") or "")[:6].upper() or None, decoder=str(m.get("decoder") or "")[:12] or None)
            elif cmd == "lockout":
                r.lockout()
            elif cmd == "notch":
                r.set_notch(m.get("on"), m.get("hz"), m.get("q"), m.get("auto"))
            elif cmd == "hotspot_save":
                r.set_hotspot(m.get("name"), m.get("freq"), m.get("cc"), m.get("ts"), m.get("tg"), m.get("mode"))
            elif cmd == "skip":
                r.skip()
            elif cmd == "lockout_temp":
                r.lockout_temp(float(m.get("minutes", 30)))
            elif cmd == "lockout_clear":
                r.lockout_clear()
            elif cmd == "priority":
                r.set_priority(m.get("bank"), m.get("ch"))
            elif cmd == "record":
                r.record(bool(m["on"]))
            elif cmd == "rtty_clear":
                r.decoders.rtty_log = []
            elif cmd == "decoder":
                r.set_decoder(m.get("id", ""), m.get("sub", "auto"))
                r.remember_run(m.get("id", ""), m.get("sub", "auto"))
            elif cmd == "hotspot_net":
                # The hotspot network picker: FreeDMR runs the dongle from AndySDR (BlueDV is closed first);
                # BrandMeister / Fusion / D-Star go through BlueDV (AndySDR lets go of the dongle and opens BlueDV).
                mode = m.get("mode") if m.get("mode") in r.HOTSPOT_MODES else "all"
                r.set_hotspot(mode=mode)
                from . import companion
                loop = asyncio.get_running_loop()
                if mode == "off":
                    # Hotspot off: nothing may use the dongle, so it never transmits next to the receivers
                    if r.decoders.active == "dsd" and (r.decoders.sub == "bm" or r.decoders.netdmr is not None):
                        r.set_decoder("", "")
                    msg = await loop.run_in_executor(None, lambda: companion.stop(self.s))
                    msg = (msg + " – " if msg else "") + "Hotspot off: the dongle is not transmitting"
                elif mode == "freedmr":
                    msg = await loop.run_in_executor(None, lambda: companion.stop(self.s))
                    r.set_decoder("dsd", "bm")
                else:
                    sub = "hotspot" if mode == "all" else mode
                    r.set_decoder("dsd", sub)            # stops AndySDR's own hotspot, freeing the dongle
                    await asyncio.sleep(1.0)
                    msg = await loop.run_in_executor(None, lambda: companion.start(self.s, force=True))
                if msg:
                    self._reply(c, "event", {"level": "info", "text": msg})
            elif cmd == "centre":
                r.rx3.centre_signal() if m.get("rx") == "discone" else r.centre_signal()
            elif cmd == "aero_centre":
                r.aero_centre()
            elif cmd == "device":
                r.set_device(m["key"])
            elif cmd == "gps_set":
                r.gps.configure(enabled=m.get("enabled"), port=m.get("port"), baud=m.get("baud"), hours=m.get("hours"))
            elif cmd == "hotspot_find":                 # Settings > Receivers: which COM port the hotspot dongle is on
                from .mmdvm import find_dongles
                skip = []
                try:
                    if r.s.get("gps_enabled"):
                        skip.append((r.gps.state or {}).get("port") or "")
                except Exception:                        # noqa: BLE001
                    pass
                dm = getattr(getattr(r, "decoders", None), "netdmr", None)
                if dm is not None and getattr(dm, "modem", None) is not None:
                    skip.append(dm.modem_port())             # AndySDR's own FreeDMR hotspot has it open
                ports = await asyncio.get_running_loop().run_in_executor(None, lambda: find_dongles(skip))
                self._reply(c, "hotspot_ports", {"ports": ports, "saved": r.s.get("hotspot_modem_port") or ""})
            elif cmd == "gps_ports":
                r._emit("gps", r.gps.snapshot(with_ports=True))
            elif cmd == "bias_test":
                r.bias_test()
            elif cmd == "device_setting":
                r.device_setting(m["key"], m["value"])
            elif cmd == "gain_cal":
                if m.get("stop"):
                    r.gaincal_stop("stopped")
                else:
                    ok, why = r.gaincal_start(m.get("band") or "")
                    if not ok:
                        self._reply(c, "event", {"level": "warn", "text": why})
            elif cmd == "gain_cal_use":
                try:
                    r.set_gain_with_squelch(float(m.get("gain")), m.get("was", r.s["rf_gain"]))
                except (TypeError, ValueError):
                    pass
            elif cmd == "gain_cal_list":
                self._reply(c, "gaincal_saved", r.gaincal_saved())
            elif cmd == "trunk_status":
                self._reply(c, "trunk", _trunk_state(r))
            elif cmd == "trunk_list":
                self._reply(c, "trunk_list", {"which": m.get("which", "channels"),
                                              "text": _trunk_read(m.get("which", "channels"))})
            elif cmd == "trunk_save":
                ok, why = _trunk_write(m.get("which", "channels"), m.get("text", ""))
                self._reply(c, "event", {"level": "info" if ok else "warn",
                                         "text": why or "Saved. Restart the decoder to use the new list."})
                self._reply(c, "trunk", _trunk_state(r))
            elif cmd == "rtl_dongles":
                from .devices import list_rtl_native
                ds = await asyncio.get_running_loop().run_in_executor(None, list_rtl_native)
                self._reply(c, "rtl_dongles", {"list": [{"index": d.index, "serial": d.serial, "name": d.label} for d in ds]})
            elif cmd == "rtl_serial":
                rx = getattr(r, "satrx", None)
                if rx is not None and rx.busy():
                    self._reply(c, "event", {"level": "warn", "text": "The second receiver is recording a pass – change the serial afterwards"})
                else:
                    from . import rtleeprom
                    from .devices import list_rtl_native
                    try:
                        old, new = await asyncio.get_running_loop().run_in_executor(
                            None, lambda: rtleeprom.change_serial(int(m["index"]), str(m["serial"])))
                        self._reply(c, "event", {"level": "info", "text": f"Serial changed {old or '(none)'} → {new}. Unplug that dongle and plug it back in, then press ⟳ Find in the second receiver box."})
                    except (ValueError, RuntimeError, KeyError) as e:
                        self._reply(c, "event", {"level": "error", "text": f"Serial not changed: {e}"})
                    ds = await asyncio.get_running_loop().run_in_executor(None, list_rtl_native)
                    self._reply(c, "rtl_dongles", {"list": [{"index": d.index, "serial": d.serial, "name": d.label} for d in ds]})
            elif cmd == "usb_restart":
                # restart one idle dongle's USB in software (like unplug + replug) through the administrator task
                rx = getattr(r, "satrx", None)
                ser = str(m.get("serial", "")).strip()
                loop = asyncio.get_running_loop()
                if rx is not None and rx.busy():
                    self._reply(c, "event", {"level": "warn", "text": "The second receiver is recording a pass – restart the dongle afterwards"})
                elif not re.match(r"^[0-9A-Za-z]{1,16}$", ser):
                    self._reply(c, "event", {"level": "warn", "text": "That dongle has no plain serial – give it one first (Set serial)"})
                else:
                    from . import usbreset
                    from .devices import list_rtl_native
                    ds = await loop.run_in_executor(None, lambda: list_rtl_native(with_positions=False))
                    n = sum(1 for d in ds if d.serial == ser)
                    if n == 0:
                        self._reply(c, "event", {"level": "warn", "text": f"No idle dongle has serial {ser} (one AndySDR is using shows no serial) – switch its receiver off first"})
                    elif n > 1:
                        self._reply(c, "event", {"level": "warn", "text": f"Two dongles have serial {ser}, so a restart cannot tell which – give one its own serial, or unplug it by hand"})
                    else:
                        self._reply(c, "event", {"level": "info", "text": f"Restarting dongle {ser} through Windows (about 15 seconds)…"})
                        ok, why = await loop.run_in_executor(None, lambda: usbreset.restart_by_task([ser]))
                        self._reply(c, "event", {"level": "info" if ok else "error",
                                                 "text": (f"Dongle {ser} restarted – press ⟳ Find in its receiver box." if ok
                                                          else f"Dongle {ser} not restarted: {why}")})
                        await asyncio.sleep(4)
                        ds = await loop.run_in_executor(None, list_rtl_native)
                        self._reply(c, "rtl_dongles", {"list": [{"index": d.index, "serial": d.serial, "name": d.label} for d in ds]})
            elif cmd == "satrx_gain_cal":
                rx = getattr(r, "satrx", None)
                if rx is None:
                    self._reply(c, "event", {"level": "warn", "text": "There is no second receiver."})
                elif m.get("stop"):
                    rx.gaincal_stop("stopped")
                else:
                    ok, why = rx.gaincal_start(m.get("freq"))
                    if not ok:
                        self._reply(c, "event", {"level": "warn", "text": why})
            elif cmd == "refresh_devices":
                devs = await asyncio.get_running_loop().run_in_executor(None, r.refresh_devices)
                self._reply(c, "devices", devs)
            elif cmd == "add_rtltcp":
                lst = list(self.s.get("rtl_tcp_servers", []))
                if m["addr"] not in lst:
                    lst.append(m["addr"])
                self.s["rtl_tcp_servers"] = lst
                self.s.save()
                devs = await asyncio.get_running_loop().run_in_executor(None, r.refresh_devices)
                self._reply(c, "devices", devs)
            elif cmd == "mem_update":
                r.memory.update(m["bank"], m["ch"], m["fields"])
                self._broadcast("memory", r.memory.all())
            elif cmd == "mem_delete":
                r.memory.delete(m["bank"], m["ch"])
                self._broadcast("memory", r.memory.all())
            elif cmd == "mem_bank":
                r.memory.set_bank(m["bank"], m["fields"])
                self._broadcast("memory", r.memory.all())
            elif cmd == "mem_clear":
                r.memory.clear_bank(m["bank"])
                self._broadcast("memory", r.memory.all())
            elif cmd == "import_csv":
                from .memory import parse_radioreference_csv
                res = parse_radioreference_csv(m["text"])
                added, overflow = r.memory.import_channels(int(m.get("bank", 1)), res["channels"],
                                                           bool(m.get("replace")), m.get("bank_name"), m.get("banks", 1),
                                                           {"file": m.get("filename"), "file_date": m.get("file_date")} if m.get("filename") else None)
                if res["talkgroups"]:
                    r.memory.import_talkgroups(res["talkgroups"])
                self._broadcast("memory", r.memory.all())
                self._reply(c, "import_result", {"added": added, "overflow": overflow, "file": m.get("filename") or "",
                                                 "skipped": res["skipped"],
                                                 "duplicates": res.get("duplicates", 0) + getattr(r.memory, "last_dupes", 0),
                                                 "talkgroups": len(res["talkgroups"])})
            elif cmd == "clear_activity":
                r.clear_activity()
            elif cmd == "audio":
                c.audio = bool(m.get("on", True))
                self._hook_rx3_audio(r)
            elif cmd == "alert_test":
                self.alerts.add("test", "Test alert from AndySDR", time.strftime("Sent at %H:%M:%S – if you can read this on the tablet, alerts work."))
                self._reply(c, "event", {"level": "info", "text": "Test alert sent – the tablet app shows it within a few seconds"})
            elif cmd == "hidden_buttons":
                # CUSTOMISE: the buttons hidden on the front panel are kept here so every screen (PC, tablet, phone) matches
                ids = [str(x)[:80] for x in (m.get("ids") or []) if isinstance(x, str)][:300]
                self.s["hidden_buttons"] = ids
                self.s.save()
                self._broadcast("hidden_buttons", ids)
            elif cmd == "settings":
                allowed = {"scan_delay": float, "scan_dwell": float, "search_threshold_db": float,
                           "require_password_local": bool, "deemphasis_us": int, "theme": str, "rsp2_hf_only": bool,
                           "password": str, "mute_digital_audio": bool, "dsd_audio_via_andysdr": bool, "auto_gain": bool, "dsd_gate": bool, "update_check": bool, "update_auto_download": bool, "update_auto_install": bool,
                           "alert_pager": bool, "alert_emergency": bool, "alert_priority": bool, "alert_capture": bool, "alert_pass": bool, "alert_health": bool,
                           "alert_watch": bool, "watch_list": clean_watch_list,
                           "adsb_rx": lambda v: v if v in ("rsp2", "discone", "dongle") else "",
                           "after_job": lambda v: v if v in ("adsb", "park", "ft8", "previous") else "adsb", "park_freq": lambda v: int(min(2e9, max(1e5, float(v)))),
                           "stations_folder": lambda v: str(v or "").strip().strip('"')[:260],
                           "ism_pins": lambda v: {str(k)[:120]: str(n)[:30] for k, n in dict(v).items()} if isinstance(v, dict) else {},
                           "ntfy_enabled": bool, "ntfy_topic": ntfy.clean_topic, "ntfy_server": ntfy.clean_server,
                           "bm_host": lambda v: re.sub(r"[^A-Za-z0-9.:-]", "", str(v))[:100] or "51.68.220.36",
                           "bm_port": lambda v: max(1, min(65535, int(float(v)))),
                           "bm_id": lambda v: re.sub(r"\D", "", str(v))[:9],
                           "bm_callsign": lambda v: re.sub(r"[^A-Za-z0-9]", "", str(v)).upper()[:8],
                           "bm_password": lambda v: str(v)[:64],
                           "bm_api_key": lambda v: str(v).strip()[:2000],
                           "bm_device_id": lambda v: re.sub(r"\D", "", str(v))[:9],
                           "start_bluedv": bool, "bluedv_path": lambda v: str(v).strip().strip('"')[:260],
                           "hotspot_modem_port": lambda v: re.sub(r"[^A-Za-z0-9/._-]", "", str(v)).strip()[:40],
                           "freedmr_tgs": lambda v: re.sub(r"[^0-9,]", "", str(v).replace(" ", ","))[:200],
                           "hotspot_rf_level": lambda v: max(0, min(100, int(float(v)))),
                           "hotspot_tx_offset": lambda v: max(-20000, min(20000, int(float(v)))),
                           "hotspot_rx_offset": lambda v: max(-20000, min(20000, int(float(v)))),
                           "dmr_db_auto": bool, "start_with_windows": bool, "lrpt_fill_wide": bool, "tidy_min_fill": lambda v: max(0, min(95, int(float(v))))}
                for k, v in m.get("values", {}).items():
                    if k in allowed:
                        if k == "password" and (not self._is_local(c.peer) or len(str(v)) < 4):
                            continue
                        if k in ("bm_password", "bm_api_key") and not self._is_local(c.peer):
                            continue
                        self.s[k] = allowed[k](v)
                if self.s.get("ntfy_enabled") and not ntfy.clean_topic(self.s.get("ntfy_topic")):
                    self.s["ntfy_topic"] = ntfy.new_topic()          # a long random name nobody else will guess
                self.s.save()
                if "start_with_windows" in m.get("values", {}):
                    want = bool(self.s["start_with_windows"])
                    ok, why = autostart.apply(want)
                    if not ok:
                        self.s["start_with_windows"] = False
                        self.s.save()
                        self._reply(c, "event", {"level": "warn", "text": why or "That could not be changed"})
                    else:
                        self._reply(c, "event", {"level": "info", "text":
                                                 "AndySDR will start when you sign in to Windows" if want else
                                                 "AndySDR will no longer start by itself"})
                    self._broadcast("autostart", autostart.status())
                elif not m.get("quiet"):
                    self._reply(c, "event", {"level": "info", "text": "Settings saved"})
            elif cmd == "survey_report":
                self._reply(c, "survey_report", r.survey_report())
            elif cmd == "tm_list":
                calls = await asyncio.get_running_loop().run_in_executor(None, r.tm.calls)
                self._reply(c, "tm_list", {"calls": calls})
            elif cmd == "tm_keep":
                p = r.tm.path(m.get("id"))
                if p:
                    dst = os.path.join(data_dir(), "recordings", "call_" + os.path.basename(p))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copyfile(p, dst)
                    self._reply(c, "event", {"level": "info", "text": "Kept in Recordings: " + os.path.basename(dst)})
            elif cmd == "tm_clear":
                await asyncio.get_running_loop().run_in_executor(None, r.tm.clear)
                self._reply(c, "tm_list", {"calls": []})
            elif cmd == "msg_search":
                if r.msgdb is None:
                    self._reply(c, "msg_results", {"rows": [], "error": "The message history could not be opened"})
                else:
                    rows = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: r.msgdb.search(m.get("q", ""), m.get("kind", ""), m.get("days", 7), m.get("limit", 500)))
                    self._reply(c, "msg_results", {"rows": rows, "counts": r.msgdb.counts(float(m.get("days") or 7)),
                                                   "tag": str(m.get("tag") or "")[:16]})
            elif cmd == "replay_save":
                name = r.replay_save(m.get("secs") or 30)
                self._reply(c, "event", {"level": "info" if name else "warn",
                                         "text": f"Saved the last {int(m.get('secs') or 30)} s as a recording ({name})" if name else "Nothing was heard in that time"})
                if name:
                    self._reply(c, "recordings", self._recordings())
            elif cmd == "delete_capture":
                self._delete_capture(c, m.get("kind"), m.get("f"))
            elif cmd == "save_download":
                self._save_download(c, m.get("kind"), m.get("f"), m.get("name"))
            elif cmd == "save_as":
                self._save_as(c, m.get("name"), text=m.get("text"), url=m.get("url"))
            elif cmd == "open_folder":
                self._open_folder(c, m.get("which"))
            elif cmd == "sondehub_now":
                lat, lon = self.s.get("adsb_lat"), self.s.get("adsb_lon")
                if lat is None or lon is None:
                    self._reply(c, "sondehub", {"error": "Set My position first (ADS-B tab or Settings > Location)"})
                else:
                    from . import sondehub
                    rows = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: sondehub.fetch(float(lat), float(lon), float(self.s.get("sondehub_km", 350))))
                    self._reply(c, "sondehub", {"rows": rows} if rows is not None else {"error": "SondeHub could not be reached"})
            elif cmd == "sonde_hunt_now":
                jobs = r.scheduler.jobs()
                job = next((j for j in jobs if j.get("action") == "sondehunt"), None)
                if job is None:
                    r.scheduler.save_job({"name": "Weather balloons: find & track", "freq": 403000000, "mode": "NFM",
                                          "action": "sondehunt", "start": "23:10", "duration": 130, "days": [],
                                          "priority": 2, "enabled": False})
                    job = next((j for j in r.scheduler.jobs() if j.get("action") == "sondehunt"), None)
                if job:
                    r.scheduler.run_now(job["id"])
            elif cmd == "prop":
                self._reply(c, "prop", r.proplog.view(max(1, min(14, int(m.get("days") or 2)))))
            elif cmd == "images":
                self._reply(c, "images", self._images())
            elif cmd == "recordings":
                self._reply(c, "recordings", self._recordings())
            elif cmd == "capture_unknown":
                r.rx3.capture_unknown()
            elif cmd == "unknown_list":
                from . import unknowns
                self._reply(c, "unknown", unknowns.listing())
            elif cmd == "unknown_edit":
                from . import unknowns
                unknowns.edit(m.get("id"), name=m.get("name"), note=m.get("note"))
            elif cmd == "unknown_delete":
                from . import unknowns
                unknowns.delete(m.get("id"))
                self._reply(c, "unknown", unknowns.listing())
            elif cmd == "decoders":
                self._reply(c, "decoders", r.decoders.available())
            elif cmd == "mesh_connect":
                r.mesh.connect(m.get("kind", "serial"), m.get("target", ""), m.get("pin", ""))
            elif cmd == "mesh_disconnect":
                r.mesh.disconnect(forget=True)
            elif cmd == "mesh_send":
                r.mesh.send(str(m.get("conv", "")), str(m.get("text", "")))
            elif cmd == "mesh_advert":
                r.mesh.advert(bool(m.get("flood", True)))
            elif cmd == "mesh_refresh":
                r.mesh.refresh()
            elif cmd == "mesh_name":
                r.mesh.set_name(str(m.get("name", "")).strip())
            elif cmd == "mesh_radio":
                r.mesh.set_radio(m["freq"], m["bw"], m["sf"], m["cr"])
            elif cmd == "mesh_channel_add":
                r.mesh.add_channel(int(m.get("idx", 1)), str(m.get("name", "")), str(m.get("secret", "")))
            elif cmd == "mesh_channel_remove":
                r.mesh.remove_channel(int(m["idx"]))
            elif cmd == "mesh_clear":
                r.mesh.clear_history(m.get("conv"))
            elif cmd == "mesh_ble_scan":
                r.mesh.scan_ble()
            elif cmd == "fetch_decoders":
                r.decoders.download_missing(
                    done=lambda: self._from_radio("decoders", r.decoders.available()))
            elif cmd == "pager_clear":
                r.pager.clear()
            elif cmd == "diag_save":
                if not self._is_local(c.peer):
                    return
                def save_diag():
                    try:
                        rep = self._last_check if (self._last_check and time.time() - self._last_check["when"] < 120) else self._run_checks()
                        data = diagnose.build_zip(rep, self.s.data, extra=_diag_extra(r))
                        dest_dir = downloads_dir()
                        os.makedirs(dest_dir, exist_ok=True)
                        dest = os.path.join(dest_dir, time.strftime("AndySDR-diagnostics-%Y%m%d-%H%M.zip"))
                        with open(dest, "wb") as f:
                            f.write(data)
                        text, lvl = f"Saved to your Downloads folder: {os.path.basename(dest)}", "info"
                    except Exception as e:      # noqa: BLE001
                        text, lvl = f"Could not save the diagnostics: {e}", "warn"
                    self.loop.call_soon_threadsafe(self._reply, c, "event", {"level": lvl, "text": text})
                threading.Thread(target=save_diag, name="diag-save", daemon=True).start()
            elif cmd == "check_system":
                def run_check():
                    try:
                        rep = self._run_checks()
                    except Exception as e:      # noqa: BLE001
                        rep = {"items": [diagnose.item("err", "info", "The check could not run", str(e)[:200])],
                               "summary": {"ok": 0, "warn": 0, "bad": 0, "info": 1}, "when": time.time(), "version": VERSION}
                    self.loop.call_soon_threadsafe(self._reply, c, "check_result", rep)
                threading.Thread(target=run_check, name="check-system", daemon=True).start()
            elif cmd == "rep_marks":
                obs = r.scheduler.sats.observer()
                try:
                    km = float(m.get("max_km") or 0)
                except (TypeError, ValueError):
                    km = 0
                if r.repeaters.due():
                    r.repeaters.refresh()
                self._reply(c, "rep_marks", {"marks": r.repeaters.marks(km, obs[0] if obs else None, obs[1] if obs else None),
                                             "status": r.repeaters.status(), "pos": bool(obs), "km": km})
            elif cmd in ("rep_query", "rep_store_all", "rep_scan"):
                obs = r.scheduler.sats.observer()
                lat, lon = (obs[0], obs[1]) if obs else (None, None)
                try:
                    km = float(m.get("max_km") or 0)
                except (TypeError, ValueError):
                    km = 0
                if cmd == "rep_query":
                    rows, total = r.repeaters.query(m.get("text", ""), m.get("band", ""), m.get("mode", ""), km, lat, lon,
                                                    limit=int(m.get("limit") or 400))
                    if not r.repeaters.rows and r.repeaters.due():
                        r.repeaters.refresh()
                    elif r.repeaters.rows and r.repeaters.due():
                        r.repeaters.refresh()                    # stale: refresh quietly, keep showing the old list
                    self._reply(c, "repeaters", {"rows": rows, "total": total, "status": r.repeaters.status(),
                                                 "bands": r.repeaters.bands(), "pos": [lat, lon] if obs else None})
                else:
                    rows, total = r.repeaters.query(m.get("text", ""), m.get("band", ""), m.get("mode", ""), km, lat, lon, limit=100)
                    chans = []
                    for x in rows:
                        digital = [k for k in x["modes"] if k != "FM"]
                        use = "FM" if "FM" in x["modes"] else digital[0]
                        chans.append({"freq": int(round(x["out"] * 1e6)), "mode": "NFM" if use == "FM" else "DIG",
                                      "name": repeaters.memory_name(x), "decoder": "dsd" if use != "FM" else "",
                                      "tone": f"{x['tone']:g}" if x.get("tone") else ""})
                    if cmd == "rep_scan" and not obs:
                        self._reply(c, "event", {"level": "warn", "text": "Set your position first so AndySDR knows which repeaters are nearest"})
                    elif not chans:
                        self._reply(c, "event", {"level": "warn", "text": "Nothing in the list to store"})
                    elif cmd == "rep_scan":
                        r.store_repeaters(int(m.get("bank") or 0), chans, replace=True, bank_name="NEAR REPEATERS", scan=True)
                    else:
                        r.store_repeaters(int(m.get("bank") or 0), chans)
            elif cmd == "bm_tg" and self.s.get("hotspot_mode") == "freedmr":
                # The same window for FreeDMR: the list lives in the settings and goes with the hotspot's login
                act = m.get("action", "list")
                try:
                    if act == "all":
                        self._reply(c, "bm_tg_all", {"all": freedmr.all_groups(), "net": "FreeDMR"})
                    else:
                        if act in ("add", "remove", "forget") and freedmr.change(self.s, act, m["tg"], bool(m.get("park"))):
                            self._freedmr_relogin(r)
                        self._broadcast("bm_tg", freedmr.profile(self.s))
                        if act in ("add", "remove") and not m.get("quiet"):
                            self._reply(c, "event", {"level": "info", "text": ("Added" if act == "add" else "Removed") +
                                                     f" TG {m['tg']} - the FreeDMR hotspot logs in again with it"})
                except (ValueError, KeyError) as e:
                    self._reply(c, "bm_tg", {"error": str(e) or "That did not work"})
            elif cmd == "bm_tg":
                # BrandMeister static talkgroups: list / add / remove (runs off the event loop - it is a web call)
                act = m.get("action", "list")

                def parked(tg, on):
                    p = [int(x) for x in (self.s.get("bm_tg_parked") or []) if str(x).isdigit()]
                    p = [x for x in p if x != tg] + ([tg] if on else [])
                    self.s["bm_tg_parked"] = p[-60:]
                    self.s.save()

                def work():
                    if act == "all":
                        return {"all": self.bmapi.all_groups()}
                    if act == "add":
                        self.bmapi.add(int(m["tg"]), m.get("slot", 0))
                        parked(int(m["tg"]), False)
                    elif act == "remove":
                        self.bmapi.remove(int(m["tg"]), m.get("slot", 0))
                        parked(int(m["tg"]), bool(m.get("park")))
                    elif act == "forget":
                        parked(int(m["tg"]), False)
                    prof = self.bmapi.profile()
                    prof["parked"] = [{"tg": t, "name": self.bmapi.name(t)} for t in (self.s.get("bm_tg_parked") or [])
                                      if t not in {x["tg"] for x in prof["static"]}]
                    return prof
                try:
                    prof = await asyncio.get_running_loop().run_in_executor(None, work)
                    if act == "all":
                        self._reply(c, "bm_tg_all", prof)
                    else:
                        self._broadcast("bm_tg", prof)
                    if act in ("add", "remove") and not m.get("quiet"):
                        self._reply(c, "event", {"level": "info", "text": ("Added" if act == "add" else "Removed") +
                                                 f" TG {m['tg']} - BrandMeister applies it within a minute"})
                except (bmapi.BmApiError, ValueError, KeyError) as e:
                    self._reply(c, "bm_tg", {"error": str(e) or "That did not work"})
            elif cmd == "rep_refresh":
                started = r.repeaters.refresh()
                self._reply(c, "event", {"level": "info", "text": "Downloading the UK repeater list ..." if started
                                         else "A download is already running"})
            elif cmd == "rep_store":
                r.store_repeater(int(m.get("bank") or 0), int(round(float(m["freq"]) * 1e6)), m.get("mode") or "NFM",
                                 str(m.get("name", ""))[:16], str(m.get("tone") or ""), str(m.get("decoder") or ""))
            elif cmd == "heard_clear":
                r.lastheard.clear()
            elif cmd == "dmrdb_refresh":
                started = r.dmrdb.refresh(force=True)
                self._reply(c, "event", {"level": "info", "text": "Downloading the callsign list ..." if started
                                         else "A download is already running"})
            elif cmd == "acars_info":
                mid = int(m.get("id") or 0)
                rec = next((x for x in list(r.datalink.acars) if x.get("id") == mid), None)
                if rec is None:
                    self._reply(c, "acars_info", {"id": mid, "error": "That message is no longer in the list"})
                else:
                    async def _info(rec=rec):
                        try:
                            d = await asyncio.get_running_loop().run_in_executor(
                                None, acarsinfo.explain, rec, getattr(r.adsb, "info", None))
                        except Exception as e:                      # noqa: BLE001
                            log.exception("acars info")
                            d = {"id": rec.get("id"), "error": str(e)}
                        self._reply(c, "acars_info", d)
                    asyncio.create_task(_info())
            elif cmd == "datalink_clear":
                r.datalink.clear(m.get("which", "all"))
            elif cmd == "pager_alias":
                r.pager.set_alias(m["capcode"], m.get("name", ""))
            elif cmd == "pager_highlight":
                r.pager.set_highlight(m["capcode"], bool(m.get("on", True)))
            elif cmd == "ism_start":
                try:
                    r.start_ism(int(float(m.get("freq") or 0)))
                except (TypeError, ValueError):
                    r.start_ism()
            elif cmd == "ism_stop":
                r.stop_ism()
            elif cmd == "ism_clear":
                r.ism.clear()
            elif cmd == "meshsdr_start":
                if any(k in m for k in ("freq", "bw", "sf")):
                    r.meshsdr.set_cfg(freq=m.get("freq"), bw=m.get("bw"), sf=m.get("sf"))
                if m.get("rx") == "discone":
                    if r.decoders.active == "meshsdr":
                        raise ValueError("MeshCore is running on the RSP2 - press Stop first")
                    r.rx3.decoder_start("meshsdr")
                else:
                    r.start_meshsdr()
            elif cmd == "meshsdr_stop":
                if r.rx3.decoder_active() == "meshsdr":
                    r.rx3.decoder_stop()
                r.stop_meshsdr()
            elif cmd == "meshsdr_clear":
                r.meshsdr.clear()
            elif cmd == "meshsdr_channel_add":
                if not r.meshsdr.add_channel(str(m.get("spec", ""))):
                    self._reply(c, "event", {"level": "warn", "text": "Enter a #hashtag channel name or a 32-digit hex key"})
            elif cmd == "meshsdr_channel_remove":
                r.meshsdr.remove_channel(str(m.get("spec", "")))
            elif cmd == "adsb_start":
                r.start_adsb()
            elif cmd == "adsb_stop":
                r.stop_adsb()
            elif cmd == "adsb_rsp2":
                r.adsb_on_rsp2(bool(m.get("on")), str(m.get("antenna") or ""))
            elif cmd == "adsb_clear":
                r.adsb.clear()
            elif cmd == "aprs_status":
                self._reply(c, "aprs", r.aprs.snapshot())
                self._reply(c, "rt950", r.rt950.status())
            elif cmd == "aprs_clear":
                r.aprs.clear()
            elif cmd == "aprs_call":
                r.s["aprs_call"] = re.sub(r"[^A-Za-z0-9/-]", "", str(m.get("call") or "")).upper()[:10]
                r.s.save()
                self._reply(c, "aprs", r.aprs.snapshot())
            elif cmd == "rt950_cfg":                     # stopping waits for Bluetooth to let go: not on the server's own thread
                on, adr = m.get("on"), m.get("address")
                await asyncio.get_running_loop().run_in_executor(None, lambda: r.rt950.configure(on=None if on is None else bool(on), address=adr))
            elif cmd == "rt950_scan":
                r.rt950.scan()
            elif cmd == "ais_clear":
                r.ais.clear()
            elif cmd == "ais_start":
                rx = "dongle" if (m.get("rx") == "dongle" or r.s.get("rsp2_hf_only")) else "rsp2"   # the RSP2 has no VHF aerial when it is HF only (19 Dec)
                r.s["ais_rx"] = rx
                r.s.save()
                loop = asyncio.get_running_loop()
                if rx == "dongle":
                    if r.decoders.active == "ais":
                        r.stop_ais()
                    await loop.run_in_executor(None, lambda: r.rx3.configure(enabled=True, job="ais"))
                else:
                    if getattr(r.rx3, "mode", None) == "ais":
                        await loop.run_in_executor(None, lambda: r.rx3.configure(job="back"))
                    r.start_ais()
            elif cmd == "ais_stop":
                if r.decoders.active == "ais":
                    r.stop_ais()
                if getattr(r.rx3, "mode", None) == "ais":
                    await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx3.configure(job="back"))
            elif cmd == "space_status":
                self._reply(c, "space", self._space_status(r))
                self._reply(c, "packets", self._space_status(r, "canvas"))
            elif cmd == "zombie_status":
                r.zombies.refresh_tles(bool(m.get("force")))
                self._reply(c, "zombie", r.zombies.status())
            elif cmd == "zombie_listen":
                zrx = "dongle" if (m.get("rx") == "dongle" or r.s.get("rsp2_hf_only")) else "rsp2"
                r.s["zombie_rx"] = zrx
                r.s.save()
                ok, text = await asyncio.get_running_loop().run_in_executor(None, lambda: r.zombies.listen(str(m.get("id", "")), m.get("i", 0), zrx))
                self._reply(c, "event", {"level": "info" if ok else "warn", "text": text})
                self._reply(c, "zombie", r.zombies.status())
            elif cmd == "zombie_stop":
                r.zombies.stop()
                self._reply(c, "zombie", r.zombies.status())
            elif cmd == "zombie_clear":
                r.zombies.clear()
            elif cmd == "adsb_pos":
                r.adsb.set_position(m.get("lat"), m.get("lon"))
            elif cmd == "adsb_lookup":
                r.adsb.lookup(m.get("icao"))
            elif cmd == "adsb_share":
                r.adsb.set_share(bool(m.get("on")))
            elif cmd == "adsb_option":
                r.adsb.set_option(str(m.get("key", "")), m.get("value"))
            elif cmd == "update_check":
                self.updater.check(manual=True)
            elif cmd == "update_download":
                self.updater.download()
            elif cmd == "update_install":
                why = None if m.get("force") else self._install_blocker()
                if why:
                    # closing AndySDR mid-pass loses the pass (3 Dec 13:45; 14 Dec 03:26 the dipole's 63 deg Meteor pass,
                    # which the old check - main radio only - missed): wait, then install by itself
                    r._emit("event", {"level": "info", "text": f"Update waiting: {why}. It installs by itself as soon as "
                                      "the radio is free."})
                    self._install_when_free(asked=True)
                else:
                    self.updater.install()
            elif cmd == "update_skip":
                self.updater.skip()
            elif cmd == "update_open":
                if self._is_local(c.peer):
                    self.updater.open_page()
            elif cmd == "auto_identify":
                r.set_auto_identify(bool(m.get("on", True)))
            elif cmd == "schedule":
                self._reply(c, "schedule", r.scheduler.status())
            elif cmd == "schedule_save":
                r.scheduler.save_job(m["job"])
            elif cmd == "schedule_delete":
                r.scheduler.delete_job(str(m["id"]))
            elif cmd == "pass_note":
                r.scheduler.set_pass_note(m.get("key"), m.get("rx") or "", m.get("text") or "")
            elif cmd == "sat_cfg":
                kw = {k: m[k] for k in ("enabled", "freq", "min_el", "from", "to", "days", "track", "gain_mode", "gain", "hidden", "both") if k in m}
                if "gain_mode" in kw and kw["gain_mode"] not in ("knob", "fixed", "auto"):
                    kw["gain_mode"] = "knob"
                if "gain" in kw:
                    try:
                        kw["gain"] = None if kw["gain"] in (None, "") else float(kw["gain"])
                    except (TypeError, ValueError):
                        kw["gain"] = None
                if "freq" in kw:
                    kw["freq"] = int(kw["freq"])
                if "min_el" in kw:
                    kw["min_el"] = max(0.0, min(80.0, float(kw["min_el"])))
                for b in ("enabled", "track", "hidden"):
                    if b in kw:
                        kw[b] = bool(kw[b])
                r.scheduler.sats.set_cfg(str(m.get("id")), **kw)
                r.scheduler.sats.refresh_tles()
                r.scheduler._emit()
            elif cmd == "satrx_cfg":
                kw = {k: m[k] for k in ("enabled", "device", "gain", "gain_mode", "both", "bias", "ppm") if k in m}
                try:
                    r.satrx.configure(who=(c.peer or "?"), **kw)
                except (TypeError, ValueError):
                    r._emit("event", {"level": "warn", "text": "Second receiver: a setting was not understood"})
                r.scheduler._emit()
            elif cmd == "satrx_check":
                lvl, text = await asyncio.get_running_loop().run_in_executor(None, r.satrx.check)
                self._reply(c, "event", {"level": lvl, "text": text, "rx2": True})
                r.scheduler._emit()
            elif cmd == "satrx_gain":
                try:
                    r.satrx.set_gain(m.get("gain"))
                except (TypeError, ValueError):
                    r._emit("event", {"level": "warn", "text": "Second receiver: that gain was not understood"})
                if m.get("final"):
                    r.scheduler._emit()
            elif cmd == "satrx_view":
                if m.get("on", True):
                    ok, text = await asyncio.get_running_loop().run_in_executor(None, lambda: r.satrx.begin_preview(m.get("freq"), m.get("bw"), m.get("secs")))
                    self._reply(c, "event", {"level": "info" if ok else "warn", "text": text, "rx2": True})
                else:
                    await asyncio.get_running_loop().run_in_executor(None, r.satrx.stop_preview)
                r.scheduler._emit()
            elif cmd == "rx3_cfg":
                kw = {k: m[k] for k in ("enabled", "device", "gain", "sondes", "showers", "job", "scan_lo", "scan_hi", "scan_step", "scan_sq", "scan_mode", "scan_src", "scan_want", "passes", "pass_gain", "pass_max_el", "share", "share_port", "wide") if k in m}
                await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx3.configure(**kw))
            elif cmd == "wf_fine":                 # this screen can draw the fine waterfall: how many bins it wants
                c.fine = max(0, min(65536, int(m.get("bins") or 0)))
                c.fine = 1 << (c.fine.bit_length() - 1) if c.fine >= 1024 else 0
                self._fine_views(r)
            elif cmd == "rx_view":
                rid = m.get("id")
                c.view = rid if rid in r.receivers.ids() else None
                self._fine_views(r)
                self._hook_rx3_audio(r)
                if c.view == "discone" and getattr(r, "rx3", None) is not None:
                    # a screen watching the discone wants its sound. After a restart the discone came back silent:
                    # the screen re-sent its view on reconnecting but nothing turned the sound back on (12 Dec)
                    r.rx3.want_audio = True
                self._reply(c, "rx_view", {"id": c.view})
            elif cmd == "receivers":
                self._reply(c, "receivers", r.receivers.list())
            elif cmd == "rx_cmd":
                ok, err = r.receivers.command(m.get("id", ""), m.get("action", ""),
                                              **{k: m[k] for k in ("freq", "mode", "value", "sub") if k in m})
                self._reply(c, "receivers", r.receivers.list() if ok else {"error": err})
            elif cmd == "rx4_cfg":
                kw = {k: m[k] for k in ("enabled", "device", "gain", "freq", "bias", "ppm", "mode", "bw", "hold") if k in m}
                try:
                    await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx4.configure(**kw))
                except ValueError as e:
                    self._reply(c, "event", {"level": "warn", "text": str(e)})
                self._reply(c, "rx4", r.rx4.status())
            elif cmd == "rx4_centre":
                ok, text = await asyncio.get_running_loop().run_in_executor(None, r.rx4.centre)
                self._reply(c, "event", {"level": "info" if ok else "warn", "text": "L-band: " + text})
                self._reply(c, "rx4", r.rx4.status())
            elif cmd == "rx5_cfg":
                kw = {k: m[k] for k in ("enabled", "device", "gain", "bias", "ppm", "keep") if k in m}
                try:
                    await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx5.configure(**kw))
                except ValueError as e:
                    self._reply(c, "event", {"level": "warn", "text": str(e)})
                self._reply(c, "rx5", r.rx5.status())
            elif cmd == "rx5_status":
                await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx5.candidates(True))
                self._reply(c, "rx5", r.rx5.status())
            elif cmd == "rx4_status":
                await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx4.candidates(True))
                self._reply(c, "rx4", r.rx4.status())
            elif cmd == "rx3_status":
                await asyncio.get_running_loop().run_in_executor(None, lambda: r.rx3.candidates(True))
                self._reply(c, "rx3", r.rx3.status())
            elif cmd == "rx3_manual":
                r.rx3.manual_on(bool(m.get("on")))
            elif cmd == "rx3_tune":
                r.rx3.manual_tune(freq=m.get("freq"), mode=m.get("mode"))
            elif cmd == "rx3_set":
                r.rx3.manual_set(**{k: m[k] for k in ("gain", "squelch", "mode", "audio") if k in m})
            elif cmd == "satrx_refresh":
                await asyncio.get_running_loop().run_in_executor(None, lambda: r.satrx.candidates(True))
                r.scheduler._emit()
            elif cmd == "sat_observer":
                if r.scheduler.sats.set_observer(m.get("lat"), m.get("lon"), m.get("alt")):
                    r.scheduler.sats.refresh_tles()
                else:
                    r._emit("event", {"level": "warn", "text": "Satellites: latitude / longitude not understood"})
                r.scheduler._emit()
            elif cmd == "sat_refresh":
                r.scheduler.sats.refresh_tles(force=True)
            elif cmd == "antenna_map":
                sr = r.scheduler._satrx() if m.get("rx") == "rx2" else None
                pl = sr.passlog if sr is not None else getattr(r, "passlog", None)
                self._reply(c, "antenna_map", dict(pl.antenna_map(m.get("n") or 12) if pl else {"passes": 0, "points": [], "sectors": {}, "text": ""}, rx=m.get("rx") or ""))
            elif cmd == "geo_look":
                self._reply(c, "geo_look", self._geo_look(r, m.get("lon")))
            elif cmd == "schedule_run":
                r.scheduler.run_now(str(m["id"]))
            elif cmd == "schedule_stop":
                r.scheduler.stop_job()
            elif cmd == "mem_add_many":
                chans = [{"freq": int(x["freq"]), "mode": str(x.get("mode", "NFM")), "name": str(x.get("name", ""))[:32],
                          "tag": str(x.get("tag", ""))[:32], "decoder": str(x.get("decoder", ""))}
                         for x in m.get("channels", [])[:1000]]
                added, overflow = r.memory.import_channels(int(m.get("bank", 1)), chans, False, m.get("bank_name"))
                self._broadcast("memory", r.memory.all())
                self._reply(c, "event", {"level": "info", "text": f"Added {added} channels to bank {int(m.get('bank', 1))}"
                                         + (f" ({overflow} did not fit)" if overflow else "")})
        except Exception as e:
            log.exception("command %s", cmd)
            self._reply(c, "event", {"level": "error", "text": f"{cmd}: {e}"})

    # ---------------------------------------------------------------- run
    async def serve(self):
        self.loop = asyncio.get_running_loop()
        host = self.s["server_host"]
        port = int(self.s["server_port"])
        srv = await asyncio.start_server(self.handle, host, port, limit=8 * 1024 * 1024)
        log.info("AndySDR server on http://%s:%d  (LAN: %s)", host, port, lan_addresses())
        self.updater.start()
        self.radio.dmrdb.start()
        async with srv:
            await srv.serve_forever()


# ------------------------------------------------------------------- WebSocket framing
def _ais_src(r):
    """Where AIS is running now: "rsp2", "dongle" (the discone's own dongle) or None."""
    if getattr(r.decoders, "active", None) == "ais":
        return "rsp2"
    if getattr(getattr(r, "rx3", None), "mode", None) == "ais":
        return "dongle"
    return None


def _ws_frame(payload, opcode):
    n = len(payload)
    if n < 126:
        hdr = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        hdr = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        hdr = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return hdr + payload


async def _ws_read(reader):
    """Read one complete (possibly fragmented) message. Returns (opcode, bytes)."""
    chunks, first_op = [], None
    while True:
        b1, b2 = await reader.readexactly(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        masked, n = b2 & 0x80, b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", await reader.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", await reader.readexactly(8))[0]
        if n > 32 * 1024 * 1024:
            return None, b""
        mask = await reader.readexactly(4) if masked else b"\x00\x00\x00\x00"
        data = bytearray(await reader.readexactly(n))
        if masked:
            # fast unmask
            m = (mask * (n // 4 + 1))[:n]
            data = bytes(a ^ b for a, b in zip(data, m)) if n < 4096 else \
                (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")
        if op >= 8:            # control frame in the middle of a message
            return op, bytes(data)
        if first_op is None:
            first_op = op
        chunks.append(bytes(data))
        if fin:
            return first_op, b"".join(chunks)
