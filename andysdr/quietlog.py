"""Errors that are safe to carry on after, but should not vanish without trace.

`swallowed(log, "devices:120")` goes where an `except Exception:` used to do nothing.  The first time each place
fires it writes a warning with the full error to the log file; after that it is only a debug line, so a fault that
repeats many times a second cannot flood the log.
"""
import sys

_seen = set()


def swallowed(log, where):
    first = where not in _seen
    if first:
        _seen.add(where)
    exc = sys.exc_info()
    if exc[0] is None:
        return
    if first:
        log.warning("ignored error at %s: %s: %s (shown once)", where, exc[0].__name__, exc[1], exc_info=exc)
    else:
        log.debug("ignored error at %s: %s", where, exc[1])
