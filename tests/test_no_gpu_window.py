"""The desktop window must start with the graphics chip switched off (Vi54 graphics memory leak, 28 Dec 2026)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import config, main  # noqa: E402

KEY = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
config.data_dir = lambda: tempfile.gettempdir()


class Fake:
    def start(self, **kw):
        self.seen, self.kw = os.environ.get(KEY), kw


AP = "--autoplay-policy=no-user-gesture-required"          # and it may start its own sound: AUDIO ON is remembered (29 Dec 2026)
for before, want in ((None, "--disable-gpu " + AP), ("--lang=en", "--lang=en --disable-gpu " + AP), ("--disable-gpu", "--disable-gpu " + AP),
                     (AP, AP + " --disable-gpu"), ("--autoplay-policy=document-user-activation-required", "--autoplay-policy=document-user-activation-required --disable-gpu")):
    os.environ.pop(KEY, None)
    if before is not None:
        os.environ[KEY] = before
    w = Fake()
    main._start_webview(w)
    assert w.seen == want, (before, w.seen)
    assert w.kw["private_mode"] is False
print("OK")
