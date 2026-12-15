"""Spot pictures that contain nothing (all one colour) so they can be thrown away instead of saved."""
import os

try:
    from PIL import Image
    import numpy as np
except Exception:          # Pillow missing: never claim a picture is blank
    Image = None


def is_blank(path):
    """True if the picture is one flat colour (or very nearly): no signal was decoded."""
    if Image is None:
        return False
    try:
        with Image.open(path) as im:
            im = im.convert("L")
            w, h = im.size
            if w * h == 0:
                return True
            k = max(1, max(w, h) // 600)
            if k > 1:
                im = im.reduce(k)
            a = np.asarray(im, dtype=np.float32)
    except Exception:
        return False
    if float(a.std()) < 1.5:
        return True
    vals, counts = np.unique(a.astype(np.uint8), return_counts=True)
    return counts.max() / a.size > 0.998


def discard_if_blank(path):
    """Delete the file if blank; returns True when it was removed."""
    if is_blank(path):
        try:
            os.remove(path)
        except OSError:
            return False
        return True
    return False


def rotate_180(path):
    """Turn a picture upside down in place (north-up for Meteor passes heading north). True if done."""
    if Image is None:
        return False
    try:
        with Image.open(path) as im:
            out = im.rotate(180)
            out.save(path)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- how filled-in a satellite picture is
GOOD_FILL = 50.0          # a picture at least this filled in is worth keeping
_SKIP = ("map", "corrected", "project", "false_color", "composite_")


def scanline_fill(path):
    """How much of a satellite picture's scan lines hold data.

    A scan line the receiver missed comes out as a row of pure black. Counted between the first and the
    last line that has data (the start and end of a pass are low and weak, so they are not blamed on the
    antenna). Returns (fill_percent, lines_between_first_and_last) or None if the picture cannot be read.
    """
    if Image is None:
        return None
    try:
        with Image.open(path) as im:
            a = np.asarray(im.convert("RGB"))
    except Exception:
        return None
    if a.ndim != 3 or a.shape[0] < 20:
        return None
    black = (a.max(axis=2) == 0).mean(axis=1) >= 0.98          # rows that are (nearly) all pure black
    have = np.flatnonzero(~black)
    if have.size < 10:
        return 0.0, 0
    # Static is not a picture: a receiver that lost the signal still fills the lines with random speckle.
    # Real scan lines are smooth along the row (a pixel looks like its neighbour); noise is not.
    g = a.astype(np.float32).mean(axis=2)
    x0 = g[:, :-1] - g[:, :-1].mean(axis=1, keepdims=True)
    x1 = g[:, 1:] - g[:, 1:].mean(axis=1, keepdims=True)
    corr = (x0 * x1).sum(axis=1) / (np.sqrt((x0 ** 2).sum(axis=1) * (x1 ** 2).sum(axis=1)) + 1e-9)
    noisy = (g.std(axis=1) > 8) & (corr < 0.4)
    bad = black | noisy
    span = bad[have[0]:have[-1] + 1]
    return round(100.0 * (1.0 - float(span.mean())), 1), int(span.size)


def folder_fill(out_dir):
    """The fill figure for one pass's pictures: the median over the plain (uncorrected, no map) ones.

    Returns {"pct": ..., "lines": ...} or None when there is nothing to measure.
    """
    import glob
    files = []
    for f in glob.glob(os.path.join(out_dir, "**", "*.png"), recursive=True):
        name = os.path.basename(f).lower()
        if name.startswith("rgb") or "_rgb_" in name or "msu" in name:
            if not any(w in name for w in _SKIP):
                files.append(f)
    vals = [v for v in (scanline_fill(f) for f in sorted(files)[:24]) if v is not None and v[1] > 0]
    if not vals:
        return None
    vals.sort()
    pct, lines = vals[len(vals) // 2]
    # One median figure says how the pass went on average; what you want to know is how many pictures are worth
    # keeping.  A picture under GOOD_FILL is mostly black bands and static.
    good = sum(1 for p, _ln in vals if p >= GOOD_FILL)
    return {"pct": pct, "lines": lines, "good": good, "n": len(vals)}


# --------------------------------------------------------------------------- filling thin dropouts
# Meteor LRPT sends its picture in strips 8 scan lines tall; a strip lost to a dip in the signal comes out as a band of
# pure black. 14 Dec 2026, 03:19 pass: 360 of 1,640 lines black, 15 of the 20 gaps a single strip (8 lines) or two.
# A gap that thin is filled by blending the line above into the line below - weather pictures change little over
# 8-16 km. Wider gaps are left black: filling them would be inventing cloud.
FILL_MAX_LINES = 16       # one or two missing strips
_BLACK = 2                # a pixel at or under this in every colour is "no data"


def fill_dropouts(path, max_gap=FILL_MAX_LINES):
    """Fill thin black bands (up to max_gap lines, with picture above and below) in place.

    Only no-data pixels are replaced, so a map outline drawn across a gap stays. Returns the number of lines filled
    (0 if nothing was filled or the picture can't be read). (Pale grey corrupt strips are not touched yet: a block-wise
    try on 14 Dec left dark dashes along the coastlines.)"""
    if Image is None:
        return 0
    try:
        with Image.open(path) as im:
            mode = im.mode
            if mode not in ("L", "RGB", "RGBA"):
                return 0
            a = np.asarray(im).copy()
    except Exception:
        return 0
    a3 = a[:, :, None] if a.ndim == 2 else a
    col = a3[:, :, :3] if a3.shape[2] >= 3 else a3
    nodata = (col <= _BLACK).all(axis=2)
    frac = nodata.mean(axis=1)
    gap = frac >= 0.9                                         # a lost strip (a few map-outline pixels allowed)
    good = frac < 0.5
    h = a3.shape[0]
    filled = 0
    i = 0
    while i < h:
        if not gap[i]:
            i += 1
            continue
        j = i
        while j < h and gap[j]:
            j += 1
        n = j - i                                             # rows i .. j-1 are the gap
        if n <= max_gap and i > 0 and j < h and good[i - 1] and good[j]:
            above = a3[i - 1].astype(np.float32)
            below = a3[j].astype(np.float32)
            for k in range(n):
                t = (k + 1) / (n + 1)
                row = above * (1 - t) + below * t
                m = nodata[i + k]
                a3[i + k][m] = np.clip(np.rint(row[m]), 0, 255).astype(a3.dtype)
            filled += n
        i = j
    if not filled:
        return 0
    try:
        out = a3[:, :, 0] if a.ndim == 2 else a3
        Image.fromarray(np.ascontiguousarray(out), mode).save(path)
    except Exception:
        return 0
    return filled


def fill_folder(out_dir, max_gap=FILL_MAX_LINES):
    """fill_dropouts on every picture of one pass (not the map projections, whose lines are warped).
    Returns {"files": n, "lines": most lines filled in one picture}."""
    import glob
    n = most = 0
    for f in glob.glob(os.path.join(out_dir, "**", "*.png"), recursive=True):
        if "project" in os.path.basename(f).lower():
            continue
        k = fill_dropouts(f, max_gap)
        if k:
            n += 1
            most = max(most, k)
    return {"files": n, "lines": most}


# --------------------------------------------------------------------------------------------------------------------
# A folder of the mended pictures, easy to find outside AndySDR (14 Dec 2026: "all images that have been fixed go to it")
FIXED_DIR_NAME = "AndySDR Meteor fixed"
FIXED_KEEP = ("_corrected",)          # the straightened colour composites, with and without the coastline map
FIXED_QUALITY = 92


def fixed_dir_default():
    return os.path.join(os.path.expanduser("~"), "Pictures", FIXED_DIR_NAME)


def fixed_name(out_dir, satellite=""):
    """'2026-12-14 14-47 Meteor-M N2-4' from a pass folder like lrpt_20261214_144747_240k_rx2 + dataset satellite."""
    import re
    base = os.path.basename(os.path.normpath(out_dir))
    m = re.search(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})", base)
    when = f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}-{m.group(5)}" if m else base
    sat = str(satellite or "")
    m2 = re.match(r"METEOR-M(\d)-(\d)", sat.upper())
    if m2:
        sat = f"Meteor-M N{m2.group(1)}-{m2.group(2)}"
    return (when + " " + sat).strip() if sat and "unknown" not in sat.lower() else when + " Meteor"


# pic 1, pic 2... always in this order: MCIR with map, MCIR, natural colour with map, natural colour, false colours
FIXED_ORDER = ("mcir_corrected_map", "mcir_corrected", "msa_corrected_map", "msa_corrected",
               "avhrr_221_false_color_corrected", "124_false_color_corrected")


def _fixed_rank(path):
    b = os.path.splitext(os.path.basename(path))[0].lower()
    for i, key in enumerate(FIXED_ORDER):
        if b.endswith(key):
            return (i, b)
    return (len(FIXED_ORDER), b)


def remember_fixed(out_dir, dest):
    try:
        with open(os.path.join(out_dir, "fixed_folder.txt"), "w", encoding="utf-8") as fh:
            fh.write(dest)
    except OSError:
        pass


def fixed_folder_of(out_dir):
    """Where a pass's pictures were copied in the fixed folder, or None."""
    try:
        with open(os.path.join(out_dir, "fixed_folder.txt"), encoding="utf-8") as fh:
            d = fh.read().strip()
        return d if d and os.path.isdir(d) else None
    except OSError:
        return None


def upside_down(path_a, path_b):
    """True if picture b is picture a turned 180 degrees (both shrunk and compared); None if it can't tell."""
    if Image is None:
        return None
    try:
        def small(p):
            with Image.open(p) as im:
                a = np.asarray(im.convert("L").resize((160, 120))).astype(np.float32)
            return (a - a.mean()) / (a.std() + 1e-6)
        a, b = small(path_a), small(path_b)
        same, turned = float((a * b).mean()), float((a * b[::-1, ::-1]).mean())
        if max(same, turned) < 0.3:
            return None
        return turned > same
    except Exception:                      # noqa: BLE001
        return None


def export_fixed(out_dir, dest_root, satellite="", quality=FIXED_QUALITY, into=None):
    """Copy one pass's mended colour pictures (straightened, with and without map) into dest_root/<date time satellite>/
    as JPEG. The originals stay where they are. Returns the folder written, or None if nothing was copied."""
    import glob
    if Image is None or not dest_root:
        return None
    pics = [f for f in glob.glob(os.path.join(out_dir, "**", "*.png"), recursive=True)
            if "_rgb_" in os.path.basename(f).lower() and any(k in os.path.basename(f).lower() for k in FIXED_KEEP)
            and "project" not in os.path.basename(f).lower()]
    if not pics:
        return None
    if into:                                              # a better version of a pass already copied: replace it
        dest = into
        for f in glob.glob(os.path.join(dest, "*.jpg")):
            try:
                os.remove(f)
            except OSError:
                pass
    else:
        # named by the date alone (15 Dec, Andy's choice); a second pass on the same day adds its time
        full = fixed_name(out_dir, satellite)             # '2026-12-14 14-47 Meteor-M N2-4'
        dest = os.path.join(dest_root, full[:10])
        if os.path.isdir(dest) and os.listdir(dest):
            dest = os.path.join(dest_root, full[:16])
    n = 0
    for i, f in enumerate(sorted(pics, key=_fixed_rank), 1):
        try:
            os.makedirs(dest, exist_ok=True)
            name = f"{os.path.basename(dest)} pic {i}.jpg"              # '2026-12-14 pic 1.jpg' (15 Dec, Andy's choice)
            with Image.open(f) as im:
                im.convert("RGB").save(os.path.join(dest, name), quality=quality)
            n += 1
        except Exception:                  # noqa: BLE001
            continue
    return dest if n else None
