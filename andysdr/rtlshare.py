"""Share an RTL-SDR dongle on the home network as a standard rtl_tcp server (21 Dec 2026).

Andy wanted SDR++ and SDR# on his Legion laptop to use the discone's dongle.  AndySDR owns that dongle (a dongle can only
be opened by one program), so a switch on the Discone's settings card hands it over: AndySDR's own Discone receiver stops,
and this server takes the dongle and speaks the ordinary rtl_tcp protocol, so SDR++ ("RTL-TCP" source) and SDR# ("RTL-SDR
(TCP)" source) connect to  <this PC>:1234  and tune, change gain and listen as if the dongle were in the laptop.

The protocol (same as rtl_tcp.exe):
    server -> client, once:  b"RTL0", tuner type (uint32 big endian), number of gain steps (uint32 big endian)
    server -> client, then:  unsigned 8-bit interleaved I/Q at the sample rate the client asked for
    client -> server, any time:  5 bytes = command (uint8) + value (uint32 big endian)

Safety: rtl_tcp has no password, so only machines on the home network (private addresses, this PC, and Tailscale's
100.64.x.x range) are let in.  One client at a time, like rtl_tcp.  When nobody has been connected for a while the Discone
is handed back to AndySDR by the caller (see Rx3), so a forgotten switch does not leave VDL2 / AIS off for days.
"""
import ipaddress
import logging
import socket
import struct
import threading
import time

import numpy as np

log = logging.getLogger("andysdr.rtlshare")

DEFAULT_PORT = 1234
BLOCK = 65536                       # samples per read (27 ms at 2.4 MS/s)
DEFAULT_RATE = 2048000              # what rtl_tcp starts at; clients set their own straight away
DEFAULT_FREQ = 100000000
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")

# rtl_tcp command numbers
SET_FREQ, SET_RATE, SET_GAIN_MODE, SET_GAIN, SET_PPM, SET_IF_GAIN, SET_TEST, SET_AGC = 1, 2, 3, 4, 5, 6, 7, 8
SET_DIRECT, SET_OFFSET, SET_XTAL_RTL, SET_XTAL_TUNER, SET_GAIN_INDEX, SET_BIAS = 9, 10, 11, 12, 13, 14


def allowed(addr):
    """True for this PC, the home network and Tailscale - never the open internet."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local:
        return True
    if ip.version == 4:
        return ip.is_private or ip in _TAILSCALE
    return ip.is_private


def to_u8(iq):
    """The dongle wrapper hands out floats (raw - 127.4) / 128; give the client its bytes back, exactly."""
    out = np.empty(len(iq) * 2, np.uint8)
    out[0::2] = np.clip(np.rint(iq.real * 128.0 + 127.4), 0, 255)
    out[1::2] = np.clip(np.rint(iq.imag * 128.0 + 127.4), 0, 255)
    return out.tobytes()


class RtlShare:
    def __init__(self, dev, port=DEFAULT_PORT, host="0.0.0.0", on_state=None):
        self.dev = dev
        self.port = int(port)
        self.host = host
        self.on_state = on_state            # called (no arguments) when a client connects or leaves
        self.srv = None
        self.run = False
        self.client = ""                    # address of the connected program, "" = nobody
        self.clients_total = 0
        self.rejected = 0
        self.bytes_sent = 0
        self.error = ""
        self.idle_since = time.time()       # when the last program left (or the server started)
        self._conn = None
        self._threads = []

    # ------------------------------------------------------------------ start / stop
    def start(self):
        """Opens the dongle and starts listening.  Raises with a plain message if either is not possible."""
        d = self.dev
        d.set_sample_rate(DEFAULT_RATE)
        d.set_center(DEFAULT_FREQ)
        d.open()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.host, self.port))
            s.listen(2)
            s.settimeout(0.5)
            self.port = s.getsockname()[1]                   # (port 0 = pick a free one, for the tests)
        except OSError as e:
            try:
                d.close()
            except Exception:      # noqa: BLE001
                pass
            raise RuntimeError(f"cannot listen on port {self.port}: {e}") from e
        self.srv = s
        self.run = True
        self.idle_since = time.time()
        t = threading.Thread(target=self._accept, name="rtlshare", daemon=True)
        t.start()
        self._threads.append(t)
        log.info("rtl_tcp share: %s on port %d", getattr(d, "label", "dongle"), self.port)

    def stop(self):
        self.run = False
        c = self._conn
        if c is not None:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass
        if self.srv is not None:
            try:
                self.srv.close()
            except OSError:
                pass
        self.srv = None
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(3)
        self._threads = []
        try:
            self.dev.close()
        except Exception:      # noqa: BLE001
            pass
        self.client = ""

    # ------------------------------------------------------------------ network
    def _accept(self):
        while self.run:
            try:
                conn, addr = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            ip = addr[0]
            if not allowed(ip):
                self.rejected += 1
                log.warning("rtl_tcp share: refused %s (not on the home network)", ip)
                self._drop(conn)
                continue
            if self.client:
                self.rejected += 1
                log.info("rtl_tcp share: refused %s (%s is already connected)", ip, self.client)
                self._drop(conn)
                continue
            self.client = ip                                 # taken now, so a second program is refused straight away
            t = threading.Thread(target=self._serve, args=(conn, ip), name="rtlshare-client", daemon=True)
            t.start()
            self._threads = [x for x in self._threads if x.is_alive()] + [t]

    @staticmethod
    def _drop(conn):
        try:
            conn.close()
        except OSError:
            pass

    def _serve(self, conn, ip):
        """One client: a thread reads its commands while this one streams samples to it."""
        self.client = ip
        self.clients_total += 1
        self._conn = conn
        conn.settimeout(5)
        log.info("rtl_tcp share: %s connected", ip)
        self._state()
        cmds = threading.Thread(target=self._commands, args=(conn,), name="rtlshare-cmd", daemon=True)
        cmds.start()
        try:
            self.dev.set_sample_rate(DEFAULT_RATE)           # each program starts from rtl_tcp's defaults, with no stale samples
            self.dev.set_center(DEFAULT_FREQ)
            tuner = int(getattr(self.dev, "tuner_type", 5) or 5)
            steps = getattr(self.dev, "gain_steps", None)
            conn.sendall(b"RTL0" + struct.pack(">II", tuner, len(steps) if steps else 29))
            while self.run and cmds.is_alive():
                x = self.dev.read(BLOCK)
                if len(x) == 0:
                    time.sleep(0.01)
                    continue
                conn.sendall(to_u8(x))
                self.bytes_sent += len(x) * 2
        except (OSError, socket.timeout) as e:
            log.info("rtl_tcp share: %s left (%s)", ip, e)
        except Exception as e:      # noqa: BLE001 - a dongle problem ends this client, never the program
            log.warning("rtl_tcp share: %s", e)
            self.error = str(e)
        finally:
            self._drop(conn)
            self._conn = None
            self.client = ""
            self.idle_since = time.time()
            self._state()

    def _commands(self, conn):
        buf = b""
        try:
            conn.settimeout(1.0)
            while self.run:
                try:
                    chunk = conn.recv(256)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                buf += chunk
                while len(buf) >= 5:
                    cmd, val = struct.unpack(">BI", buf[:5])
                    buf = buf[5:]
                    self.apply(cmd, val)
        except OSError:
            return

    def _state(self):
        if self.on_state:
            try:
                self.on_state()
            except Exception:      # noqa: BLE001
                pass

    # ------------------------------------------------------------------ the dongle
    def apply(self, cmd, val):
        """One rtl_tcp command.  A command the dongle wrapper cannot do is ignored, as rtl_tcp does."""
        d = self.dev
        try:
            if cmd == SET_FREQ:
                d.set_center(val)
            elif cmd == SET_RATE:
                d.set_sample_rate(val)
            elif cmd == SET_GAIN_MODE:                       # 0 = tuner AGC, 1 = manual
                self._call("raw_gain_mode", val != 0)
            elif cmd == SET_GAIN:                            # tenths of a dB
                self._call("raw_gain", val)
            elif cmd == SET_PPM:
                d.set_ppm(struct.unpack(">i", struct.pack(">I", val))[0])
            elif cmd == SET_AGC:                             # the RTL chip's own AGC
                self._call("raw_agc", val != 0)
            elif cmd == SET_DIRECT:
                self._call("raw_direct", val)
            elif cmd == SET_OFFSET:
                self._call("raw_offset", val != 0)
            elif cmd == SET_GAIN_INDEX:
                steps = getattr(d, "_gains", None) or []
                if 0 <= val < len(steps):
                    self._call("raw_gain", steps[val])
            elif cmd == SET_BIAS:
                d.write_setting("biastee", "true" if val else "false")
            # IF gain, test mode and crystal frequencies: nothing to do on these dongles
        except Exception as e:      # noqa: BLE001
            log.warning("rtl_tcp share: command %s %s: %s", cmd, val, e)

    def _call(self, name, *a):
        f = getattr(self.dev, name, None)
        if f is not None:
            f(*a)

    # ------------------------------------------------------------------ for the screen
    def status(self):
        return {"running": self.run, "port": self.port, "client": self.client, "connections": self.clients_total,
                "refused": self.rejected, "mb": round(self.bytes_sent / 1e6, 1), "error": self.error,
                "idle_s": 0 if self.client else int(time.time() - self.idle_since)}
