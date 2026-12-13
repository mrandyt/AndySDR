"""Built-in HF weather fax (WEFAX) decoder.

HF fax is sent in USB: 1500 Hz = black, 2300 Hz = white, 120 lines per minute, IOC 576.
Start tone = 300 Hz black/white alternation, stop tone = 450 Hz, followed by phasing lines
(white pulse at line start) used to line the picture up.

Tune 1.9 kHz BELOW the published (assigned) frequency in USB, e.g. Northwood 8040.0 kHz -> 8038.1 kHz.
DWD (Germany) sends +/-425 Hz instead of +/-400 Hz and is slightly off the 1.9 kHz rule on some receivers, so the
decoder levels itself: it follows where black and white actually sit (the darkest and lightest few per cent of
each line) and stretches the picture between them.  It also reports how far the tuning is off, so a dial a little
out still gives a clean chart and you are told which way to move.
"""
import os
import struct
import time
import zlib

import numpy as np
from scipy import ndimage, signal

FS = 48000


def noise_tail(img, win=24, min_run=40):
    """How many lines at the bottom of a fax picture are just noise. When the stop tone is missed the capture keeps
    drawing static until the job ends - the 16:00 Northwood chart on 13 Dec was half chart, half snow. A chart line
    is mostly paper and smooth along the line; a noise line is greyer and changes from pixel to pixel - about twice as
    busy as the top of the same chart and clearly darker or lighter (13 Dec chart: raw 0.10 / 0.64 against 0.21 / 0.44)."""
    a = np.asarray(img, dtype=np.float32) / 255.0
    n = len(a)
    if n < min_run + win:
        return 0
    busy = np.abs(np.diff(a, axis=1)).mean(axis=1)
    level = a.mean(axis=1)
    top = slice(0, max(win, n // 4))                     # the chart itself, as it looks near the top
    ref_busy, ref_level = float(np.median(busy[top])), float(np.median(level[top]))
    noisy = (busy > 1.6 * ref_busy + 0.01) & (np.abs(level - ref_level) > 0.1)
    pad = np.pad(noisy.astype(np.float32), (win // 2, win - 1 - win // 2), mode="edge")   # no fade-out at the ends
    frac = np.convolve(pad, np.ones(win) / win, mode="valid")
    k = n
    while k > 0 and frac[k - 1] > 0.6:
        k -= 1
    tail = n - k
    return tail if tail >= min_run else 0


def despeckle(img):
    """Clean a noisy fax chart: a 3x3 median removes the salt-and-pepper grain, a 5-line vertical median removes
    thin horizontal streaks (single bad lines), then the levels are stretched so the paper comes out white and the
    lines black. Weak Northwood 4610 kHz dawn chart, 10 Dec 2026: grain gone, isobars readable."""
    a = ndimage.median_filter(img, size=(3, 3))
    a = ndimage.median_filter(a, size=(5, 1))
    lo, bg = np.percentile(a, 2), np.percentile(a, 60)
    if bg - lo < 40:                                   # hardly any ink (blank or near-blank chart): leave levels alone
        return a
    return (np.clip((a.astype(np.float32) - lo) / max(float(bg - lo), 1.0), 0, 1) * 255).astype(np.uint8)


def write_png(path, img):
    """Grey-scale uint8 2-D array -> PNG (no external libraries needed)."""
    h, w = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(png)
    os.replace(tmp, path)


PHASING_WAIT = 40          # lines (20 s at 120 lpm) to wait for phasing after a start tone before giving up
PHASING_RUN = 10           # this many phasing lines in a row start a chart even when no start tone was heard


class WefaxDecoder:
    name = "WEFAX"

    def __init__(self, out_dir, on_event=None, lpm=120, ioc=576):
        self.out_dir = out_dir
        self.on_event = on_event or (lambda *a, **k: None)
        self.lpm = lpm
        self.width = int(round(np.pi * ioc))          # 1810 px for IOC 576
        self.slant_ppm = 0.0
        self.offset = 0
        self.black, self.white = -400.0, 400.0      # where black and white sit, Hz from 1900 (follows the signal)
        self._lvl_n = 0
        self._tune_said = 0.0
        self.reset()
        b, a = signal.butter(4, 700, fs=FS)
        self.lp = (b, a)
        self.zi_r = signal.lfilter_zi(b, a) * 0
        self.zi_i = signal.lfilter_zi(b, a) * 0
        self.phase = 0.0
        self.prev = 1 + 0j

    @property
    def line_samples(self):
        return FS * 60.0 / self.lpm * (1 + self.slant_ppm * 1e-6)

    def reset(self):
        self.pix = np.zeros(0, np.float32)
        self.lines = []
        self.state = "free"           # free | phasing | image
        self.phasing_lines = []
        self._ph_run = []
        self._ph_wait = 0
        self.started = time.strftime("%Y%m%d_%H%M%S")
        self.path = None
        self._last_save = 0

    def process(self, audio):
        n = np.arange(len(audio))
        w = 2 * np.pi * 1900 / FS
        osc = np.exp(-1j * (self.phase + w * n))
        self.phase = (self.phase + w * len(audio)) % (2 * np.pi)
        z = audio * osc
        zr, self.zi_r = signal.lfilter(*self.lp, z.real, zi=self.zi_r)
        zi, self.zi_i = signal.lfilter(*self.lp, z.imag, zi=self.zi_i)
        zc = zr + 1j * zi
        prev = np.concatenate(([self.prev], zc[:-1]))
        self.prev = zc[-1] if len(zc) else self.prev
        f = np.angle(zc * np.conj(prev)) * FS / (2 * np.pi)      # -400 (black) .. +400 (white)
        self._level(f)
        px = np.clip((f - self.black) / max(200.0, self.white - self.black), 0, 1).astype(np.float32)
        self.pix = np.concatenate((self.pix, px))
        L = self.line_samples
        while len(self.pix) >= L:
            k = int(L)
            line = self.pix[:k]
            self.pix = self.pix[k:]
            self._line(line)

    def _level(self, f):
        """Follow black / white: a fax chart has plenty of both, so the 3rd and 97th percentiles of the
        instantaneous frequency are good estimates.  Only a real fax signal (spread of 500-1100 Hz) moves them."""
        f = f[np.abs(f) < 1200]
        if len(f) < 2000:
            return
        b, w = np.percentile(f, 3), np.percentile(f, 97)
        if not (500 <= w - b <= 1100):
            return
        a = 0.05
        self.black += a * (b - self.black)
        self.white += a * (w - self.white)
        self._lvl_n += 1
        centre = (self.black + self.white) / 2
        if self._lvl_n > 40 and abs(centre) > 60 and time.time() - self._tune_said > 60:
            self._tune_said = time.time()
            way = "down" if centre > 0 else "up"
            self.on_event("wefax", f"Tuning is about {abs(centre):.0f} Hz off – the picture is levelled for it, "
                                   f"but for the best result tune {abs(centre) / 1000:.2f} kHz {way}")

    def _tone(self, line):
        """Detect 300 Hz start / 450 Hz stop modulation in a line of pixel values."""
        spec = np.abs(np.fft.rfft(line - line.mean()))
        freqs = np.fft.rfftfreq(len(line), 1 / FS)
        total = spec.sum() + 1e-9
        for tone, name in ((300, "start"), (450, "stop")):
            band = (freqs > tone - 15) & (freqs < tone + 15)
            if spec[band].sum() / total > 0.25:
                return name
        return None

    def _line(self, line):
        tone = self._tone(line)
        if tone == "start":
            if self.state != "phasing":
                self.save()
                self.reset()
                self.state = "phasing"
                self.on_event("wefax", "Start tone – new chart")
            return
        if tone == "stop":
            if self.lines:
                self.save()
                self.on_event("wefax", f"Stop tone – chart saved ({len(self.lines)} lines)")
            self.reset()
            return
        # resample to image width
        idx = (np.arange(self.width + 1) * len(line) / self.width).astype(int)
        cs = np.concatenate(([0], np.cumsum(line)))
        row = (cs[idx[1:]] - cs[idx[:-1]]) / np.maximum(1, idx[1:] - idx[:-1])
        if self.state == "phasing":
            if self._is_phasing(row) and len(self.phasing_lines) < 70:
                self.phasing_lines.append(row)
                return
            # A line of start tone that was not recognised as one used to end the phasing here, before the phasing
            # lines had even begun - so nothing was lined up and the chart came out shifted sideways (Northwood,
            # 9 Dec 2026). Until phasing lines have been seen, such lines are skipped for up to 20 seconds.
            if not self.phasing_lines and self._ph_wait < PHASING_WAIT:
                self._ph_wait += 1
                return
            self._align()
            self.state = "image"
        elif self.state == "free":
            # The start tone is easy to miss (a capture that begins during it, a weak signal), and then the phasing
            # lines were drawn as picture and the chart came out shifted sideways (Northwood, 9 Dec 2026). A run of
            # phasing lines is unmistakable on its own, so line the chart up from those even with no start tone.
            if self._is_phasing(row) and len(self.phasing_lines) < 70:
                self.phasing_lines.append(row)
                return
            if len(self.phasing_lines) >= PHASING_RUN:
                ph = self.phasing_lines
                self.save()                               # whatever came before is its own picture
                self.reset()
                self.phasing_lines = ph
                self.on_event("wefax", "Phasing lines heard (no start tone) – new chart")
                self._align()
                self.state = "image"
            else:
                self.lines.extend(np.roll(r, -self.offset) for r in self.phasing_lines)   # look-alikes: ordinary picture
                self.phasing_lines = []
        if self.state == "image":
            # A run of phasing lines in the middle of a picture is the next chart starting with its start / stop tones
            # missed (weak signal): the two came out glued together, the second one shifted sideways (Northwood
            # 8040 kHz, 11 Dec 2026 - "half up, half down"). Hold phasing-looking lines back; a real run starts a
            # new, aligned chart, anything shorter goes back into the picture.
            if self._is_phasing(row) and len(self._ph_run) < 70:
                self._ph_run.append(row)
                return
            if len(self._ph_run) >= PHASING_RUN:
                ph = self._ph_run
                self.save()
                self.reset()
                self.phasing_lines = ph
                self.on_event("wefax", "Phasing lines heard (no stop / start tone) – new chart")
                self._align()
                self.state = "image"
            else:
                self.lines.extend(np.roll(r, -self.offset) for r in self._ph_run)
            self._ph_run = []
        row = np.roll(row, -self.offset)
        self.lines.append(row)
        if len(self.lines) - self._last_save >= 20:
            self.save(final=False)

    def _is_phasing(self, row):
        """A phasing line: one level all the way across except a short pulse (~5 % of the line) at the line start.
        Stations differ in which way round (black with a white pulse or white with a black one)."""
        off = np.abs(row - np.median(row)) >= 0.3
        run, best = 0, 0
        for v in np.concatenate([off, off[:len(off) // 10]]):    # longest stretch, allowing a wrap at the end
            run = run + 1 if v else 0
            best = max(best, run)
        return bool(0.025 * self.width <= best <= 0.09 * self.width and off.mean() < 0.12)

    def _align(self):
        if not self.phasing_lines:
            return
        if len(self.phasing_lines) < 3:
            self.on_event("wefax", "No phasing lines heard - the picture may be shifted sideways")
            return
        m = np.mean(np.array(self.phasing_lines), axis=0)
        k = max(3, self.width // 40)
        ext = np.concatenate([m[-k:], m, m[:k]])              # the pulse can straddle the line end
        sm = np.convolve(ext, np.ones(k) / k, mode="same")[k:-k]
        dev = np.abs(sm - np.median(m))                       # white-on-black or black-on-white
        peak = int(np.argmax(dev))
        # the middle of the pulse, not the first point of its flat top (that put a clean pulse 1.3 % early)
        r = np.roll(dev, self.width // 2 - peak)
        on = np.flatnonzero(r >= 0.5 * r.max())
        on = on[np.abs(on - self.width // 2) <= 0.1 * self.width]
        centre = int(round(on.mean() + peak - self.width // 2)) % self.width if len(on) else peak
        self.offset = int((centre - 0.025 * self.width) % self.width)   # the pulse (5 % of a line) opens the line
        self.on_event("wefax", f"Aligned picture from {len(self.phasing_lines)} phasing lines "
                               f"({'white' if sm[centre] > np.median(m) else 'black'} pulse, offset {self.offset}px)")

    def save(self, final=True):
        """Progress saves (every 20 lines) write the picture as it comes in. The final save (chart end, capture
        end) also cleans it up: the picture keeps its name, and the untouched copy is kept beside it as *_raw.png."""
        if len(self.lines) < 5:
            return None
        img = (np.clip(np.array(self.lines), 0, 1) * 255).astype(np.uint8)
        if not self.path:
            self.path = os.path.join(self.out_dir, f"wefax_{self.started}.png")
        if final and len(img) >= 50:
            try:
                write_png(self.path[:-4] + "_raw.png", img)
                cut = noise_tail(img)
                if cut and len(img) - cut >= 50:
                    img = img[:len(img) - cut]
                    self.on_event("wefax", f"{cut} lines of noise after the end of the chart trimmed off")
                img = despeckle(img)
            except Exception:
                pass
        write_png(self.path, img)
        self._last_save = len(self.lines)
        self.on_event("image", os.path.basename(self.path))
        return self.path
