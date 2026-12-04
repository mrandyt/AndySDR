"""Meteor showers: AndySDR books a GRAVES radar listen (143.049 MHz USB, counts the pings) for each peak by itself.

Radio sees meteors by day as well as by night, so the window follows when the shower's radiant is up: the night
showers run 21:30-04:50 (clear of the 21:00 and 05:00 weather faxes), the daytime Arietids 07:30-11:50 (clear of the
midday fax).  Booked at low priority, so weather jobs and satellite passes still come first.
Dates are the usual peak (night of); they move by a day or so from year to year, and the window covers that.
"""
import datetime as dt

GRAVES = 143049000

# name, month, day (evening the window starts), start, minutes, note
SHOWERS = [
    ("Quadrantids", 1, 3, "21:30", 440, "short, sharp peak - one of the year's best"),
    ("Lyrids", 4, 21, "21:30", 440, "modest, sometimes surprises"),
    ("Eta Aquariids", 5, 5, "21:30", 440, "radiant low from the UK, radio still hears it"),
    ("Arietids", 6, 7, "07:30", 260, "daytime shower - invisible to the eye, strong on radio"),
    ("Perseids", 8, 12, "21:30", 440, "the summer favourite"),
    ("Orionids", 10, 21, "21:30", 440, "fast meteors from Halley's comet"),
    ("Leonids", 11, 17, "21:30", 440, "usually modest, now and then a storm"),
    ("Geminids", 12, 13, "21:30", 440, "the year's richest shower"),
    ("Ursids", 12, 22, "21:30", 440, "small, just before Christmas"),
]
BOOK_AHEAD_DAYS = 45


def upcoming(today, ahead=BOOK_AHEAD_DAYS):
    """[(job dict)] for the shower peaks from today to `ahead` days on."""
    out = []
    for year in (today.year, today.year + 1):
        for name, m, d, start, mins, note in SHOWERS:
            day = dt.date(year, m, d)
            if today <= day <= today + dt.timedelta(days=ahead):
                out.append({"id": f"shower-{name.lower().replace(' ', '-')}-{year}",
                            "name": f"Meteor shower: {name} peak (GRAVES radar pings) – {note}",
                            "freq": GRAVES, "mode": "USB", "action": "listen", "start": start, "duration": mins,
                            "days": [], "date": day.isoformat(), "priority": 0, "enabled": True})
    return out
