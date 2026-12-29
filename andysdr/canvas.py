"""What is inside a CANVAS status packet (type 32, 248 bytes): battery, sunlight, pointing, temperatures, commands.

The order and size of the fields are those of the SatNOGS decoder "canvas", written by Adrian Bryant of LASP, the laboratory that
flies CANVAS (gitlab.com/librespacefoundation/satnogs/satnogs-decoders).  This is a separate implementation; no code was copied.

That decoder gives the numbers as sent, without units.  A unit is shown here only where it could be proved:
- volts: the 3.3 V and 12 V lines read 3288 and 12048, so they are millivolts;
- pointing: the four attitude numbers x 5e-10 have length 1 exactly, the Sun direction x 1e-4 too, and the angle off the Sun x 0.003
  degrees is the angle that direction makes with the satellite's side (35.0 and 20.0 degrees in the first packets received);
- spin x 5e-9 rad/s: it equals how far the attitude turned from one packet to the next (0.47 and 2.8 degrees a second);
- the two circuit board temperatures: a 12-bit reading in the top of a 16-bit word, 1/16 degree a step.
Everything else is listed as sent.  Sun states and the shadow flag mean what LASP documents for its MinXSS satellites (same Blue
Canyon pointing unit).
"""
import csv
import io
import math
import struct

SIZE, TYPE = 248, 32
DEG = 5e-9 * 180 / math.pi
SUN = {2: "getting ready to look for the Sun", 3: "looking for the Sun", 4: "waiting for the Sun", 5: "turning to face the Sun", 6: "facing the Sun", 7: "not Sun pointing"}

# (key, what it says, struct code, scale, unit, decimals) in the order they are sent; no unit = as sent; key "" = skipped
_V = (0.001, "V", 2)
_R = (None, "", 0)
FIELDS = [
    ("sw1", "Software version, 1st number", "B", *_R), ("sw2", "Software version, 2nd number", "B", *_R), ("sw3", "Software version, 3rd number", "B", *_R), ("image", "Software copy in use", "B", *_R),
    ("seq_auto", "Automatic sequence, state", "B", *_R), ("seq_op", "Operator sequence, state", "B", *_R), ("seq_auto_buf", "Automatic sequence, running", "H", *_R), ("seq_op_buf", "Operator sequence, running", "H", *_R),
    ("fault_acts", "Fault responses", "H", *_R), ("fault_passive", "Faults only noted", "H", *_R), ("fault_errs", "Fault check errors", "H", *_R),
    ("uptime", "Time since its computer last started", "I", 1 / 86400, "days", 2), ("cycles", "Program cycles", "H", *_R),
    ("cmd_got", "Commands received", "H", *_R), ("cmd_bad", "Commands badly formed", "H", *_R), ("cmd_no", "Commands refused", "H", *_R), ("cmd_ok", "Commands carried out", "H", *_R),
    ("", "", "I", *_R), ("cmd_fail", "Last refusal, code", "B", *_R), ("cmd_sum", "Command check sums on", "B", *_R),
    ("st_mw", "Storage, status data written", "I", *_R), ("st_mr", "Storage, status data read", "I", *_R), ("st_mp", "Storage, status data playback", "I", *_R),
    ("st_sw", "Storage, science data written", "I", *_R), ("st_sr", "Storage, science data read", "I", *_R), ("st_sp", "Storage, science data playback", "I", *_R),
    ("log", "Newest log message", "H", *_R), ("att_pkts", "Pointing unit packets", "H", *_R), ("att_alive", "Pointing unit alive", "B", *_R), ("shadow", "In the Earth's shadow (1 = yes)", "B", *_R),
    ("att_msgs", "Pointing unit messages", "H", *_R), ("att_msgs_no", "Pointing unit messages refused", "H", *_R),
    ("t_bat1", "Battery 1 temperature", "H", *_R), ("t_bat2", "Battery 2 temperature", "H", *_R), ("t_batb", "Battery board temperature", "H", *_R), ("t_pan1", "Solar panel 1 temperature", "H", *_R), ("t_pan2", "Solar panel 2 temperature", "H", *_R),
    ("i_sun", "Solar panels together, current", "H", *_R), ("v_sun", "Solar panels together, voltage", "H", *_V), ("i_pan3", "Solar panel 3 current", "H", *_R), ("v_pan3", "Solar panel 3 voltage", "H", *_V),
    ("i_att", "Pointing unit current", "H", *_R), ("v_att", "Pointing unit voltage", "H", *_V), ("i_3v3", "3.3 V line, current", "H", *_R), ("v_3v3", "3.3 V line, voltage", "H", 0.001, "V", 3),
    ("i_pan2", "Solar panel 2 current", "H", *_R), ("v_pan2", "Solar panel 2 voltage", "H", *_V), ("i_pan1", "Solar panel 1 current", "H", *_R), ("v_pan1", "Solar panel 1 voltage", "H", *_V),
    ("i_bus", "Main supply current", "H", *_R), ("v_bus", "Main supply voltage", "H", *_V), ("i_12v", "12 V line, current", "H", *_R), ("v_12v", "12 V line, voltage", "H", *_V),
    ("t_12v", "12 V converter temperature", "h", *_R), ("t_3v3", "3.3 V converter temperature", "h", *_R), ("i_bat", "Battery current (above 0 = charging)", "h", *_R), ("soc", "Battery charge", "H", 1, "%", 0), ("heater", "Battery heater", "H", *_R),
    ("o_pan1", "Solar panel 1, unloaded voltage", "H", *_V), ("o_pan2", "Solar panel 2, unloaded voltage", "H", *_V), ("o_pan3", "Solar panel 3, unloaded voltage", "H", *_V),
    ("loss_n", "Command loss timer, times run out", "B", *_R), ("mode", "Mode number", "B", *_R), ("att_cmd_ok", "Pointing commands accepted", "B", *_R), ("att_cmd_no", "Pointing commands refused", "B", *_R),
    ("err0", "Power board errors, 1st word", "I", *_R), ("err1", "Power board errors, 2nd word", "I", *_R), ("sd0", "Memory card 0 state", "B", *_R), ("sd1", "Memory card 1 state", "B", *_R), ("sd2", "Memory card 2 state", "B", *_R),
    ("flags1", "Instrument flags", "B", *_R), ("flags2", "Power and unfolding flags", "H", *_R),
    ("t_dig", "Instrument digital board temperature", "T", 0.0625, "°C", 1), ("t_ana", "Instrument analogue board temperature", "T", 0.0625, "°C", 1), ("t_cdh", "Computer board temperature", "T", 0.0625, "°C", 1), ("t_back", "Backplane temperature", "T", 0.0625, "°C", 1),
    ("p1i", "Instrument 3.3 V current", "h", *_R), ("p1v", "Instrument 3.3 V voltage", "h", *_R), ("p2i", "Instrument 1.8 V current", "h", *_R), ("p2v", "Instrument 1.8 V voltage", "h", *_R), ("p3i", "Instrument 1.0 V current", "h", *_R), ("p3v", "Instrument 1.0 V voltage", "h", *_R),
    ("p4i", "Instrument 12 V current", "h", *_R), ("p4v", "Instrument 12 V voltage", "h", *_R), ("p5i", "Instrument 2.5 V current", "h", *_R), ("p5v", "Instrument 2.5 V voltage", "h", *_R),
    ("tx_pow", "Science transmitter power", "H", *_R), ("tx_t", "Science transmitter temperature", "H", *_R), ("tx_i", "Science transmitter current", "H", *_R), ("loss_s", "Command loss timer", "I", *_R),
    ("q1", "Attitude 1", "i", 5e-10, "", 4), ("q2", "Attitude 2", "i", 5e-10, "", 4), ("q3", "Attitude 3", "i", 5e-10, "", 4), ("q4", "Attitude 4", "i", 5e-10, "", 4),
    ("r1", "Spin, axis 1", "i", DEG, "°/s", 3), ("r2", "Spin, axis 2", "i", DEG, "°/s", 3), ("r3", "Spin, axis 3", "i", DEG, "°/s", 3),
    ("w1", "Reaction wheel 1 speed", "h", *_R), ("w2", "Reaction wheel 2 speed", "h", *_R), ("w3", "Reaction wheel 3 speed", "h", *_R),
    ("off_sun", "Angle off the Sun", "H", 0.003, "°", 1), ("s1", "Sun direction 1", "h", 1e-4, "", 3), ("s2", "Sun direction 2", "h", 1e-4, "", 3), ("s3", "Sun direction 3", "h", 1e-4, "", 3),
    ("att_mode", "Pointing mode number", "B", *_R), ("sun", "Sun pointing state", "B", *_R), ("t_det", "Star camera temperature", "h", *_R), ("t_motor", "Wheel motor temperature", "h", *_R),
]
_CODE = struct.Struct(">" + "".join("h" if f[2] == "T" else f[2] for f in FIELDS) + "4x")          # the last four bytes are a check sum
assert _CODE.size == SIZE - 12
LABELS = [f[1] for f in FIELDS if f[0]]


def readings(body):
    """The contents of a packet -> {key: number}, in units where they are known; None when it is not a CANVAS status packet."""
    if len(body) != SIZE or int.from_bytes(body[:2], "big") & 0x7FF != TYPE:
        return None
    out = {}
    for (key, _name, code, scale, _unit, nd), v in zip(FIELDS, _CODE.unpack(body[12:])):
        if not key:
            continue
        v = v >> 4 if code == "T" else v
        out[key] = v if scale is None else round(v * scale, nd + 2)
    return out


def summary(body):
    """The few things to show first, and the whole list, a value with its unit for each of LABELS; None when it is not a status packet."""
    r = readings(body)
    if r is None:
        return None
    sees = r["sun"] in (5, 6) or r["off_sun"] < 180.0                # with no Sun in sight the unit sends 181 degrees
    return {"shadow": bool(r["shadow"]), "bus_v": round(r["v_bus"], 2), "soc": round(r["soc"]), "charging": r["i_bat"] > 0, "panel_v": round(max(r["v_pan1"], r["v_pan2"], r["v_pan3"]), 1),
            "off_sun": round(r["off_sun"], 1) if sees else None, "sun": SUN.get(r["sun"], f"state {r['sun']}"), "spin": round(math.sqrt(r["r1"] ** 2 + r["r2"] ** 2 + r["r3"] ** 2), 2),
            "t_cdh": round(r["t_cdh"], 1), "t_back": round(r["t_back"], 1), "up_days": round(r["uptime"], 1), "cmd_ok": r["cmd_ok"], "cmd_no": r["cmd_no"],
            "instrument": bool(r["flags2"] & 0x40), "science_tx": bool(r["flags2"] & 0x04), "software": f"{r['sw1']}.{r['sw2']}.{r['sw3']}",
            "all": [(f"{r[f[0]]:.{f[5]}f}" if f[3] is not None else str(r[f[0]])) + (" " * (f[4] not in ("", "°", "%")) + f[4] if f[4] else "") for f in FIELDS if f[0]]}


def readings_csv(packets_csv):
    """The packet spreadsheet read through -> a spreadsheet of readings (text), one line per status packet, older ones included."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["UTC", "signal dB", "bits corrected"] + [f[1] + (f" ({f[4]})" if f[4] else "") for f in FIELDS if f[0]])
    with open(packets_csv, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                r = readings(bytes.fromhex(row["contents (hex)"]))
            except (KeyError, TypeError, ValueError):
                continue
            if r:
                w.writerow([row["UTC"], row["signal dB"], row["bits corrected"]] + [f"{r[f[0]]:.{f[5]}f}" if f[3] is not None else r[f[0]] for f in FIELDS if f[0]])
    return out.getvalue()
