"""L-band export as a readable Excel sheet (server.stdc_xlsx / xlsx.build), checked by reading it back with openpyxl."""
import io, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr.server import stdc_xlsx, stdc_alert
fails = []
def check(n, ok):
    print(("PASS " if ok else "FAIL ") + n)
    if not ok: fails.append(n)
try:
    import openpyxl
except ImportError:
    print("SKIP openpyxl not installed"); sys.exit(0)
now = time.time()
M = [{"t": now - 60, "to": "Urgency · SafetyNET", "text": "PAN PAN\r\nVESSEL ADRIFT", "freq": 1537101565, "net": "safety", "who": "Burum"},
     {"t": now - 120, "to": "Safety · SafetyNET", "text": "NAVAREA I gale <warning> & \x07bell", "freq": 1537101565, "net": "safety"},
     {"t": now - 30, "to": "Routine · FleetNET", "text": "fleet note", "freq": 1537101565, "net": "fleet"},
     {"t": now - 10, "to": "Distress · SafetyNET", "text": "MAYDAY RELAY", "freq": 1537101565, "net": "safety"}]
ws = openpyxl.load_workbook(io.BytesIO(stdc_xlsx(M))).active
rows = list(ws.iter_rows(values_only=True))
check("heading row + one row a message", len(rows) == 5 and rows[0][0] == "Date" and rows[0][-1] == "Message")
check("oldest first", rows[1][-1].startswith("NAVAREA") and rows[-1][-1] == "MAYDAY RELAY")
check("XML-unsafe characters survive (<, &) and control characters are dropped", rows[1][-1] == "NAVAREA I gale <warning> & bell")
check("Windows line ends become plain line breaks", rows[2][-1] == "PAN PAN\nVESSEL ADRIFT")
check("alert column", [r[2] for r in rows[1:]] == [None, "PAN PAN", None, "MAYDAY"])
check("PAN PAN row filled red", ws["A3"].fill.fgColor.rgb == "FFFFC7CE" and ws["A2"].fill.fill_type in (None, "none"))
check("message column wide and wrapped", ws.column_dimensions["I"].width >= 100 and ws["I2"].alignment.wrap_text)
check("heading kept in view, with filter buttons", ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:I5")
check("frequency is a number", isinstance(rows[1][5], float) and abs(rows[1][5] - 1537.1016) < 1e-4)
f = list(openpyxl.load_workbook(io.BytesIO(stdc_xlsx(M, "fleet"))).active.iter_rows(values_only=True))
check("filter: FleetNET only", len(f) == 2 and f[1][3] == "FleetNET")
e = list(openpyxl.load_workbook(io.BytesIO(stdc_xlsx([]))).active.iter_rows(values_only=True))
check("empty list still makes a valid sheet", len(e) == 1)
check("PANAMA is not PAN PAN", stdc_alert({"to": "Routine", "text": "PANAMA CANAL"}) == "")
print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
