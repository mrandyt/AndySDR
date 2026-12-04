"""Who is sending the Morse, and what they say about themselves.

CW operators send their own details during a contact, in a fairly fixed form:

    CQ CQ DE G4XYZ G4XYZ K
    G4XYZ DE M7FEP = TNX FER CALL = UR RST 579 = NAME ANDY = QTH TELFORD = RIG IC7300 PWR 50W ANT DIPOLE = HW? K

This reads the decoded text word by word, finds callsigns (a station is counted once it follows DE, or is heard twice),
and files NAME/OP, RIG, PWR, ANT, QTH, RST, LOC (grid locator) and WX under the station that sent them - the call after
the latest DE.  Nothing is looked up anywhere: only what the station itself transmitted, plus the country from the
callsign prefix.
"""
import re
import time

from . import hamloc

CALL_RE = re.compile(r"^(?:[A-Z0-9]{1,3}/)?[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,3}[A-Z](?:/[A-Z0-9]{1,4})?$")
GRID_RE = re.compile(r"^[A-R]{2}[0-9]{2}(?:[A-X]{2})?$")
SEP = {"=", "<BT>", "<AA>", "<SK>", "<KN>", "<AR>", "+", "K", "KN", "BK", "<BK>", ".", ",", "?"}
FILLER = {"HR", "IS", "HERE", "HRE", "MY", "OP", "ES", "=", ":"}
NOT_CALLS = {"5NN", "TU5NN"}

# keyword -> (field, how many words it can take)
KEYS = {"NAME": ("op", 1), "NM": ("op", 1), "OP": ("op", 1), "OPR": ("op", 1),
        "RIG": ("rig", 3), "TRX": ("rig", 3), "TX": ("rig", 3), "XCVR": ("rig", 3), "TCVR": ("rig", 3), "TRCVR": ("rig", 3),
        "RADIO": ("rig", 3),
        "PWR": ("pwr", 2), "POWER": ("pwr", 2),
        "ANT": ("ant", 4), "ANTENNA": ("ant", 4),
        "QTH": ("qth", 2),
        "RST": ("rst", 1), "UR": ("rst", 1),
        "LOC": ("grid", 1), "LOCATOR": ("grid", 1), "GRID": ("grid", 1), "QRA": ("grid", 1),
        "WX": ("wx", 4)}
RST_RE = re.compile(r"^[1-5T][1-9N][1-9N]$")


def is_call(w):
    w = w.strip()
    if w in NOT_CALLS or GRID_RE.match(w) or not CALL_RE.match(w):      # JO62QM is a locator, not a call
        return False
    return bool(hamloc.country(w))


class CwLog:
    def __init__(self, home_fn=None, max_stations=200):
        self.home_fn = home_fn or (lambda: None)
        self.max = max_stations
        self.word = ""
        self.words = []           # recent words
        self.sender = None        # the station sending right now (call after the latest DE)
        self.seen = {}            # candidate call -> times heard recently
        self.stations = {}        # call -> details

    def reset(self):
        """New frequency: whoever was sending is no longer the sender."""
        self.word, self.words, self.sender, self.seen = "", [], None, {}

    def feed(self, text, fist=None, freq=None):
        """Decoded characters in; returns the stations whose details changed (list of dicts)."""
        changed = {}
        for ch in text:
            if ch in " \n":
                if self.word:
                    for st in self._word(self.word, fist, freq):
                        changed[st["call"]] = st
                self.word = ""
            elif ch == "=":                                   # BT is its own separator even without spaces
                for w in (self.word, "="):
                    if w:
                        for st in self._word(w, fist, freq):
                            changed[st["call"]] = st
                self.word = ""
            else:
                self.word += ch
        return list(changed.values())

    # ------------------------------------------------------------------ words
    def _station(self, call):
        st = self.stations.get(call)
        if st is None:
            if len(self.stations) >= self.max:
                old = min(self.stations.values(), key=lambda s: s["last"])
                self.stations.pop(old["call"], None)
            st = {"call": call, "first": int(time.time()), "last": int(time.time())}
            st.update(hamloc.place(call, "", None))
            self.stations[call] = st
        return st

    def _word(self, w, fist, freq):
        w = w.upper().strip(",.")
        if not w or w == "¿":
            return []
        self.words = (self.words + [w])[-40:]
        out = []
        prev = self.words[-2] if len(self.words) > 1 else ""
        after_key = prev in KEYS or (prev in FILLER and any(x in KEYS for x in self.words[-4:-1]))
        if is_call(w) and not after_key:                     # "RIG FT991A": a radio, not a station
            n = self.seen.get(w, 0) + 1
            self.seen[w] = n
            if len(self.seen) > 60:
                self.seen.pop(next(iter(self.seen)))
            if prev == "DE" or n >= 2:                        # after DE it is the sender; heard twice it is real
                st = self._station(w)
                st["last"] = int(time.time())
                if freq:
                    st["freq"] = int(freq)
                if prev == "DE":
                    self.sender = w
                    if fist:
                        st["fist"] = fist
                out.append(st)
        if self.sender:
            st = self.stations.get(self.sender)
            if st is not None and self._fields(st):
                if fist:
                    st["fist"] = fist
                st["last"] = int(time.time())
                out.append(st)
        return out

    def _fields(self, st):
        """Every 'KEY value...' in the last few words whose value is complete; True if something new was filed."""
        ws, filed = self.words, False
        for i in range(max(0, len(ws) - 10), len(ws)):
            key = ws[i]
            if key not in KEYS:
                continue
            field, most = KEYS[key]
            j = i + 1
            while j < len(ws) and ws[j] in FILLER:
                j += 1
            vals = []
            # a rig name can look like a callsign (FT991A, TS590SG): only the op name and RST stop at a callsign
            stop_call = field in ("op", "rst", "qth")
            while j < len(ws) and len(vals) < most and ws[j] not in SEP and ws[j] not in KEYS and ws[j] != "ES" \
                    and not (stop_call and is_call(ws[j])):
                vals.append(ws[j])
                j += 1
            if not vals or not (j < len(ws) or len(vals) >= most):    # complete only once something follows it
                continue
            val = " ".join(vals)
            if field == "rst":
                if not RST_RE.match(vals[0]):
                    continue
                val = vals[0].replace("N", "9").replace("T", "0")
            elif field == "grid":
                if not GRID_RE.match(vals[0]):
                    continue
                val = vals[0]
                st.update(hamloc.place(st["call"], val, self.home_fn()))
            elif field == "op" and not vals[0].isalpha():
                continue
            if st.get(field) != val:
                st[field] = val
                filed = True
        return filed

    def view(self, n=30):
        return sorted(self.stations.values(), key=lambda s: -s["last"])[:n]
