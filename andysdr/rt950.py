"""The Radtel RT-950 Pro as an APRS receiver, over Bluetooth (Andy, 28 Dec 2026).

The handheld listens by itself (its own aerial, its own battery) and its built-in modem hands every packet it hears to AndySDR
as KISS frames over Bluetooth Low Energy: service FFE0, notifications on characteristic FFE1.  That is how owners who published
their findings describe the maker's firmware 0.28; the open firmwares use the same.  On the radio: Bluetooth on, and KISS TNC on
in the APRS menu.  It shows itself as "walkie-talkie".

Nothing is ever written to the radio: no packets to send, no settings.  What it sends is also kept as it came (rt950_raw.txt, the
last 200 kB), because this could not be tried on a real radio before it was released.
"""
import asyncio
import logging
import os
import re
import threading
import time

from . import aprs

log = logging.getLogger("andysdr.rt950")

SERVICE = "0000ffe0-0000-1000-8000-00805f9b34fb"
NOTIFY = "0000ffe1-0000-1000-8000-00805f9b34fb"
NAMES = re.compile(r"^(walkie-?talkie|rt-?950.*|radtel.*)$", re.I)
RAW_MAX = 200_000


def plain(e):
    """A Bluetooth error in words that help."""
    t = str(e) or type(e).__name__
    low = t.lower()
    if isinstance(e, ImportError):
        return "the Bluetooth part of AndySDR is missing - reinstall AndySDR"
    if "no bluetooth adapter" in low or "not available" in low or "-2147020577" in low or "0x800710df" in low or "0x8007048f" in low or "not ready" in low:
        return "this PC has no Bluetooth, or it is switched off (Windows Settings > Bluetooth & devices)"
    if "powered off" in low or "turned off" in low:
        return "Bluetooth is switched off on this PC"
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "the radio did not answer - is it on, with Bluetooth on, and not connected to a phone?"
    return t[:160]


class Rt950Link:
    LOOK_S, WAIT_S = 10, (3, 10, 30, 60)                    # looking for the radio; pauses between tries

    def __init__(self, settings, table, emit=None, bleak=None):
        self.s, self.table, self.emit = settings, table, emit or (lambda *a: None)
        self._bleak = bleak                                 # (scanner, client): the tests put a pretend radio here
        self.state, self.error, self.device = "off", "", ""
        self.t_conn = self.t_last = 0.0
        self.packets = self.unread = self.bytes = 0
        self.found, self.scanning = [], False
        self.loop = self.thread = self._stop = None
        self._lock = threading.RLock()
        self.raw_path = os.path.join(table.folder, "rt950_raw.txt")

    # -- settings
    def cfg(self):
        return {"on": bool(self.s.get("rt950_on", False)), "address": str(self.s.get("rt950_addr", "") or "")}

    def configure(self, on=None, address=None):
        c = self.cfg()
        if address is not None:
            self.s["rt950_addr"] = str(address)[:64]
        if on is not None:
            self.s["rt950_on"] = bool(on)
        try:
            self.s.save()
        except Exception:                                   # noqa: BLE001
            log.exception("rt950: saving settings")
        n = self.cfg()
        if n != c or (n["on"] and not self.running()):
            self.stop()
            if n["on"]:
                self.start()
        self.push()

    def status(self):
        return dict(self.cfg(), state=self.state, error=self.error, device=self.device, since=self.t_conn, last=self.t_last, packets=self.packets,
                    unread=self.unread, bytes=self.bytes, found=self.found, scanning=self.scanning)

    def push(self):
        try:
            self.emit("rt950", self.status())
        except Exception:                                   # noqa: BLE001
            pass

    def _set(self, state, error=""):
        if (state, error) != (self.state, self.error):
            self.state, self.error = state, error
            if error:
                log.info("rt950: %s", error)
            self.push()

    # -- the thread
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self):
        with self._lock:
            if self.running():
                return
            self.thread = threading.Thread(target=self._main, name="rt950", daemon=True)
            self.thread.start()

    def stop(self):
        with self._lock:
            t, self.thread = self.thread, None
            loop, stop = self.loop, self._stop
        if t is not None and t.is_alive() and t is not threading.current_thread():
            if loop is not None and stop is not None:
                try:
                    loop.call_soon_threadsafe(stop.set)
                except RuntimeError:
                    pass
            t.join(6)
        self._set("off")

    shutdown = stop

    def _tools(self):
        if self._bleak:
            return self._bleak
        from bleak import BleakClient, BleakScanner
        return BleakScanner, BleakClient

    def _main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop, self._stop = loop, asyncio.Event()
        try:
            loop.run_until_complete(self._run(self._stop))
        except Exception as e:                              # noqa: BLE001
            log.exception("rt950")
            self._set("waiting", plain(e))
        finally:
            try:
                loop.close()
            except Exception:                               # noqa: BLE001
                pass
            if self.loop is loop:
                self.loop = self._stop = None

    async def _run(self, stop):
        tries = 0
        while not stop.is_set():
            t0 = time.time()
            try:
                await self._session(stop)
                why = "the radio went out of range, or was switched off"
            except Exception as e:                          # noqa: BLE001 - whatever Bluetooth does, try again later
                why = plain(e)
            if stop.is_set():
                break
            tries = 0 if time.time() - t0 > 60 else tries + 1
            self._set("waiting", why)
            try:
                await asyncio.wait_for(stop.wait(), self.WAIT_S[min(tries, len(self.WAIT_S)) - 1] if tries else self.WAIT_S[0])
            except asyncio.TimeoutError:
                pass

    @staticmethod
    def likely(name, services=()):
        return bool(NAMES.match((name or "").strip())) or (SERVICE in [str(u).lower() for u in services or ()] and not name)

    async def _session(self, stop):
        Scanner, Client = self._tools()
        want = self.cfg()["address"].lower()
        self._set("looking")

        def fits(d, adv):
            if want:
                return d.address.lower() == want
            return self.likely(d.name or getattr(adv, "local_name", ""), getattr(adv, "service_uuids", ()))
        dev = await Scanner.find_device_by_filter(fits, timeout=self.LOOK_S)
        if stop.is_set():
            return
        if dev is None:
            raise RuntimeError("no RT-950 Pro found - is it on, with Bluetooth on, close by, and not connected to a phone?")
        gone = asyncio.Event()
        loop = asyncio.get_running_loop()
        self._set("connecting")
        async with Client(dev, disconnected_callback=lambda _c: loop.call_soon_threadsafe(gone.set), timeout=20) as c:
            ch = self._pick(c)
            if ch is None:
                raise RuntimeError(f"{dev.name or dev.address} is connected, but it does not offer the packet link - update the radio's firmware (0.28 or newer)")
            reader = aprs.KissReader()
            await c.start_notify(ch, lambda _h, data: self._data(reader, bytes(data)))
            self.device, self.t_conn = dev.name or dev.address, time.time()
            self._set("connected")
            log.info("rt950: connected to %s (%s)", dev.name, dev.address)
            a, b = asyncio.ensure_future(stop.wait()), asyncio.ensure_future(gone.wait())
            try:
                await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                a.cancel()
                b.cancel()

    @staticmethod
    def _pick(c):
        """FFE1 of service FFE0; else the only thing in that service which sends by itself."""
        for s in c.services:
            if str(s.uuid).lower() == SERVICE:
                chs = [x for x in s.characteristics if "notify" in x.properties or "indicate" in x.properties]
                return next((x for x in chs if str(x.uuid).lower() == NOTIFY), chs[0] if chs else None)
        return None

    # -- packets
    def _data(self, reader, data):
        self.bytes += len(data)
        self._raw(data)
        for kind, b in reader.feed(data):
            f = aprs.from_kiss(b) if kind == "kiss" else aprs.from_text(b)
            self.t_last = time.time()
            if f is None:
                self.unread += 1
                continue
            self.packets += 1
            try:
                self.table.add(f, "RT-950 Pro")
            except Exception:                               # noqa: BLE001 - one odd packet must not end the link
                self.unread += 1
                log.exception("rt950: a packet")
        self.push()

    def _raw(self, data):
        try:
            os.makedirs(os.path.dirname(self.raw_path), exist_ok=True)
            if os.path.exists(self.raw_path) and os.path.getsize(self.raw_path) > RAW_MAX:
                os.replace(self.raw_path, self.raw_path + ".old")
            with open(self.raw_path, "a", encoding="ascii") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + data.hex(" ") + "\n")
        except OSError:
            pass

    # -- the list of radios nearby, for the box on the screen
    def scan(self):
        if self.scanning:
            return
        self.scanning = True
        self.push()

        def go():
            try:
                Scanner, _ = self._tools()
                r = asyncio.run(Scanner.discover(timeout=6, return_adv=True))
                rows = [{"address": d.address, "name": d.name or getattr(a, "local_name", "") or "", "rssi": getattr(a, "rssi", None),
                         "likely": self.likely(d.name or getattr(a, "local_name", ""), getattr(a, "service_uuids", ()))} for d, a in r.values()]
                self.found = sorted((x for x in rows if x["name"]), key=lambda x: (not x["likely"], -(x["rssi"] or -999)))[:30]
                if not any(x["likely"] for x in self.found):
                    self.emit("event", {"level": "warn", "text": "No RT-950 Pro seen over Bluetooth. Is it on, with Bluetooth on, close by, and not connected to a phone?"})
            except Exception as e:                          # noqa: BLE001
                self.emit("event", {"level": "warn", "text": "Bluetooth: " + plain(e)})
            finally:
                self.scanning = False
                self.push()
        threading.Thread(target=go, name="rt950-scan", daemon=True).start()
