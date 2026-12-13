"""Drive an MMDVM hotspot modem (e.g. the Waydtel BlueDV dongle, MMDVM_HS_Dual_Hat) from AndySDR, so AndySDR can be
the hotspot software instead of BlueDV.  Receive only from the radio side: AndySDR only passes what the network sends
on to the modem, which transmits it over the air on the hotspot frequency, exactly as BlueDV / MMDVMHost do.

The serial protocol and the frame layouts follow G4KLX's MMDVMHost (GPL-2.0): every message is
    0xE0, length, command, data...
DMR bursts from BrandMeister are adjusted the way MMDVMHost adjusts them for a simplex hotspot: the sync is changed to
the mobile-station pattern, and the colour code in the slot type / EMB is set to the hotspot's own, so a radio set to
that colour code hears it.
"""
import logging
import threading
import time

from .netdmr import golay2008
from .quietlog import swallowed

log = logging.getLogger("andysdr.mmdvm")

START = 0xE0
GET_VERSION, GET_STATUS, SET_CONFIG, SET_MODE, SET_FREQ = 0x00, 0x01, 0x02, 0x03, 0x04
DMR_DATA2 = 0x1A
ACK, NAK = 0x70, 0x7F
MODE_IDLE, MODE_DMR = 0, 2
HANG_S = 3.0                    # back to idle this long after the last network frame

MS_VOICE_SYNC = 0x7F7D5DD57DFD
MS_DATA_SYNC = 0xD5D7F77FD757
# QR(16,7,6) parity for each of the 7 EMB information bits (from MMDVMHost's ENCODING_TABLE_1676)
_QR_BASIS = [0x04F, 0x11E, 0x1B7, 0x1E2, 0x1C9, 0x0E5, 0x073]      # info bit 6 ... bit 0


def qr1676(info7):
    p = 0
    for i, b in enumerate(_QR_BASIS):
        if info7 & (1 << (6 - i)):
            p ^= b
    return (info7 << 9) | p


def _bits(data):
    return [(data[i // 8] >> (7 - i % 8)) & 1 for i in range(len(data) * 8)]


def _bytes(bits):
    return bytes(sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8))


def _put(bits, start, value, n):
    for i in range(n):
        bits[start + i] = (value >> (n - 1 - i)) & 1


def _get(bits, start, n):
    v = 0
    for i in range(n):
        v = (v << 1) | bits[start + i]
    return v


def fix_burst(data33, ftype, dtype, cc):
    """A 33-byte DMR burst as BrandMeister sends it -> the burst to transmit on a simplex hotspot.
    ftype: 0 voice, 1 voice sync, 2 data sync (from the DMRD header); dtype: voice sequence or data type."""
    b = _bits(data33)
    if ftype == 1:                                   # voice frame A: mobile-station voice sync
        _put(b, 108, MS_VOICE_SYNC, 48)
    elif ftype == 2:                                 # data / header / terminator: data sync + slot type with our CC
        _put(b, 108, MS_DATA_SYNC, 48)
        st = golay2008([(cc >> 3) & 1, (cc >> 2) & 1, (cc >> 1) & 1, cc & 1,
                        (dtype >> 3) & 1, (dtype >> 2) & 1, (dtype >> 1) & 1, dtype & 1])
        b[98:108] = st[:10]
        b[156:166] = st[10:20]
    else:                                            # voice B-F: EMB with our CC, same PI and LCSS
        emb = (_get(b, 108, 8) << 8) | _get(b, 148, 8)
        info = ((cc & 0x0F) << 3) | ((emb >> 9) & 0x07)
        cw = qr1676(info)
        _put(b, 108, cw >> 8, 8)
        _put(b, 148, cw & 0xFF, 8)
    return _bytes(b)


def frame(cmd, payload=b""):
    return bytes([START, len(payload) + 3, cmd]) + bytes(payload)


def config_v1(cc, rx_level=50, dmr_tx_level=50, tx_delay_ms=100):
    """SET_CONFIG for protocol 1 (MMDVM_HS firmware 1.4 - 1.6): simplex, DMR only."""
    p = bytearray(23)
    p[0] = 0x80                                       # simplex
    p[1] = 0x02                                       # DMR enabled
    p[2] = tx_delay_ms // 10
    p[3] = MODE_IDLE
    p[4] = int(rx_level * 2.55 + 0.5)
    p[5] = int(50 * 2.55 + 0.5)                       # CW ID level (not used)
    p[6] = cc
    p[7] = 0                                          # DMR delay
    p[8] = 128                                        # was oscillator offset
    p[10] = int(dmr_tx_level * 2.55 + 0.5)
    p[13] = 128                                       # TX DC offset
    p[14] = 128                                       # RX DC offset
    return frame(SET_CONFIG, p)


def config_v2(cc, rx_level=50, dmr_tx_level=50, tx_delay_ms=100):
    """SET_CONFIG for protocol 2 (newer firmware): simplex, DMR only."""
    p = bytearray(37)
    p[0] = 0x80
    p[1] = 0x02
    p[3] = tx_delay_ms // 10
    p[4] = MODE_IDLE
    p[5] = 128
    p[6] = 128
    p[7] = int(rx_level * 2.55 + 0.5)
    p[8] = int(50 * 2.55 + 0.5)
    p[10] = int(dmr_tx_level * 2.55 + 0.5)
    p[26] = cc
    p[28] = 128
    return frame(SET_CONFIG, p)


def freq_frame(rx_hz, tx_hz, rf_level):
    p = bytearray(14)
    p[1:5] = int(rx_hz).to_bytes(4, "little")
    p[5:9] = int(tx_hz).to_bytes(4, "little")
    p[9] = int(max(0, min(100, rf_level)) * 2.55 + 0.5)
    p[10:14] = (433000000).to_bytes(4, "little")      # POCSAG frequency (not used)
    return frame(SET_FREQ, p)


class Modem:
    """One MMDVM modem on a serial port.  open() raises OSError / RuntimeError with a plain-English reason."""

    def __init__(self, port, freq_hz, cc=1, rf_level=20, tx_offset=0, rx_offset=0, serial_factory=None):
        self.port, self.freq, self.cc = port, int(freq_hz), int(cc)
        self.rf_level, self.tx_offset, self.rx_offset = rf_level, int(tx_offset), int(rx_offset)
        self.serial_factory = serial_factory
        self.ser = None
        self.protocol = 0
        self.description = ""
        self.mode = MODE_IDLE
        self.last_tx = 0.0
        self._run = False
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._replies = []

    # ------------------------------------------------------------------ serial
    def _open_serial(self):
        if self.serial_factory:
            return self.serial_factory(self.port)
        import serial
        return serial.Serial(self.port, 115200, timeout=0.05)

    def _write(self, b):
        with self._lock:
            self.ser.write(b)

    def _read_frames(self):
        """Reads what is waiting and returns complete frames (bytes)."""
        chunk = self.ser.read(256)
        if chunk:
            self._buf += chunk
        out = []
        while self._buf:
            if self._buf[0] != START:
                del self._buf[0]
                continue
            if len(self._buf) < 2 or len(self._buf) < self._buf[1]:
                break
            n = self._buf[1]
            if n < 3:
                del self._buf[0]
                continue
            out.append(bytes(self._buf[:n]))
            del self._buf[:n]
        return out

    def _ask(self, msg, want, wait=1.5):
        """Send msg and wait for a reply whose command is in want."""
        self._write(msg)
        end = time.time() + wait
        while time.time() < end:
            for f in self._read_frames():
                if f[2] in want:
                    return f
        return None

    # ------------------------------------------------------------------ set-up
    def open(self):
        try:
            self.ser = self._open_serial()
        except Exception as e:      # noqa: BLE001 - serial raises several kinds
            raise OSError(f"Could not open {self.port} ({e}). Close BlueDV first - only one program can use the dongle") from e
        time.sleep(2.0 if not self.serial_factory else 0)       # the modem restarts when the port opens
        v = None
        for _ in range(6):
            v = self._ask(frame(GET_VERSION), (GET_VERSION,), 1.0)
            if v:
                break
        if not v:
            self.close()
            raise RuntimeError(f"No answer from a hotspot modem on {self.port}. Check the COM port (Device Manager, "
                               "USB-SERIAL CH340) and that BlueDV is closed")
        self.protocol = v[3]
        self.description = v[23:].decode("ascii", "replace").strip("\x00 ") if self.protocol == 2 else \
            v[4:].split(b"\x00")[0].decode("ascii", "replace").strip()
        cfg = (config_v2 if self.protocol == 2 else config_v1)(self.cc)
        r = self._ask(cfg, (ACK, NAK))
        if not r or r[2] == NAK:
            self.close()
            raise RuntimeError(f"The modem refused the settings (protocol {self.protocol}, {self.description})")
        r = self._ask(freq_frame(self.freq + self.rx_offset, self.freq + self.tx_offset, self.rf_level), (ACK, NAK))
        if not r or r[2] == NAK:
            self.close()
            raise RuntimeError(f"The modem refused the frequency {self.freq / 1e6:.4f} MHz - check it is in the 70 cm "
                               "band your dongle supports")
        log.info("MMDVM modem on %s: %s (protocol %d), %.4f MHz CC%d", self.port, self.description, self.protocol,
                 self.freq / 1e6, self.cc)
        self._run = True
        threading.Thread(target=self._poll, name="mmdvm", daemon=True).start()
        return self.description

    def close(self):
        self._run = False
        if self.ser is not None:
            try:
                self._write(frame(SET_MODE, [MODE_IDLE]))
            except Exception:      # noqa: BLE001
                pass
            try:
                self.ser.close()
            except Exception:      # noqa: BLE001
                pass
            self.ser = None

    # ------------------------------------------------------------------ running
    def _poll(self):
        """Ask for the status four times a second (the modem expects to hear from its host) and drop back to idle
        when the network has gone quiet.  What the modem receives over the air is ignored - AndySDR only listens."""
        while self._run and self.ser is not None:
            try:
                self._write(frame(GET_STATUS))
                self._read_frames()
                if self.mode == MODE_DMR and time.time() - self.last_tx > HANG_S:
                    self._write(frame(SET_MODE, [MODE_IDLE]))
                    self.mode = MODE_IDLE
            except Exception:      # noqa: BLE001
                swallowed(log, "mmdvm:poll")
                time.sleep(1)
            time.sleep(0.25)

    def send_dmr(self, data33, ftype, dtype):
        """Transmit one network DMR burst on the hotspot frequency."""
        if self.ser is None:
            return
        if self.mode != MODE_DMR:
            self._write(frame(SET_MODE, [MODE_DMR]))
            self.mode = MODE_DMR
        self.last_tx = time.time()
        self._write(frame(DMR_DATA2, b"\x00" + fix_burst(data33, ftype, dtype, self.cc)))


# ---------------------------------------------------------------------- finding the dongle (13 Dec)
def find_dongles(skip=(), opener=None, list_fn=None, wait=1.6):
    """Every COM port, with what is on it: a hotspot modem (answers MMDVM's GET_VERSION), a port another program has
    open (BlueDV, a programming tool ...), or something else. Windows renumbers the dongle when it moves to another USB
    socket (COM9 -> COM12, 13 Dec), and BlueDV / AndySDR then cannot find it.

    Opening a modem's port restarts it, which is harmless. Ports AndySDR itself is using (GPS, MeshCore) are skipped."""
    if list_fn is None:
        try:
            from serial.tools import list_ports as lp
        except Exception:                                # noqa: BLE001
            return []
        list_fn = lp.comports
    if opener is None:
        def opener(port):
            import serial
            return serial.Serial(port, 115200, timeout=0.05)
    skip = {str(s).upper() for s in skip if s}
    out = []
    for p in list_fn():
        dev = p.device
        desc = " ".join(x for x in (p.description, getattr(p, "manufacturer", "") or "") if x and x != "n/a").strip() or dev
        hw = (getattr(p, "hwid", "") or "").upper()
        e = {"port": dev, "desc": desc, "kind": "other", "detail": ""}
        if "0483:5740" in hw or "VID:PID=0483" in hw:  # STM32 USB serial - what MMDVM hotspot boards show as
            e["kind"] = "likely"
        if dev.upper() in skip:
            e["kind"], e["detail"] = "andysdr", "used by AndySDR (GPS / MeshCore)"
            out.append(e)
            continue
        try:
            ser = opener(dev)
        except Exception as ex:                          # noqa: BLE001
            s = str(ex).lower()
            busy = any(k in s for k in ("access", "denied", "busy", "in use", "permission"))
            e["kind"] = "busy" if busy else e["kind"]
            e["detail"] = "open in another program (BlueDV?)" if busy else "could not be opened"
            out.append(e)
            continue
        try:
            time.sleep(min(wait, 2.0))                   # the modem restarts when its port opens
            buf = b""
            for _ in range(3):
                ser.write(frame(GET_VERSION))
                end = time.time() + 0.6
                while time.time() < end:
                    buf += ser.read(256) or b""
                    i = buf.find(bytes([START]))
                    if i >= 0 and len(buf) >= i + 3 and buf[i + 2] == GET_VERSION and len(buf) >= i + buf[i + 1]:
                        v = buf[i:i + buf[i + 1]]
                        name = (v[23:] if len(v) > 4 and v[3] == 2 else v[4:]).split(b"\x00")[0]
                        e["kind"], e["detail"] = "modem", name.decode("ascii", "replace").strip() or "hotspot modem"
                        break
                    time.sleep(0.02)
                if e["kind"] == "modem":
                    break
        except Exception:                                # noqa: BLE001
            swallowed(log, "mmdvm:find")
        finally:
            try:
                ser.close()
            except Exception:                            # noqa: BLE001
                pass
        out.append(e)
    order = {"modem": 0, "busy": 1, "likely": 2, "other": 3, "andysdr": 4}
    out.sort(key=lambda d: (order.get(d["kind"], 9), d["port"]))
    return out
