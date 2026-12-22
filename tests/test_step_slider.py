"""22 Dec 2026 (Andy): "i think i need another slider ... the step size i cant find very easy".
A STEP slider sits under RF GAIN on the main screen; it follows the same step as the STEP key and the display."""
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
WEB = os.path.join(ROOT, "andysdr", "web")
html = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()
js = open(os.path.join(WEB, "app.js"), encoding="utf-8").read()
ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    ok = ok and bool(cond)


m = re.search(r'<input type="range" id="sStepSl" min="0" max="(\d+)" step="1"', html)
steps = re.search(r"const STEPS = \[([^\]]*)\];", js)
n = len(steps.group(1).split(",")) if steps else -1
check("the STEP slider is in the sliders block on the main screen", m and html.index('id="sStepSl"') > html.index('id="sGain"') and html.index('id="sStepSl"') < html.index('id="pwrBtn"'))
check("the slider has one notch for each entry of STEPS", m and int(m.group(1)) == n - 1, f"max={m and m.group(1)} steps={n}")
check("moving it sends the same stepsize command as the STEP key", re.search(r'addEventListener\("input".*?send\(\{ cmd: "stepsize", hz \}\)', js, re.S))
check("the display redraw moves the slider", "renderStepSlider(st);" in js)
check("a help entry exists for it", re.search(r'^  stepsl: \["STEP slider"', js, re.M) and 'data-help="stepsl"' in html)

node = shutil.which("node")
if not node:
    print("SKIP node not installed (behaviour checks)")
else:
    a, b = js.index("/* STEP-SLIDER-HELPERS"), js.index("/* END-STEP-SLIDER-HELPERS */")
    code = "const STEPS = [%s];\n%s\nconst out = {" % (steps.group(1), js[a:b]) + \
        'names: STEPS.map(stepName), i125: stepIndex(12500), i833: stepIndex(8333.33), i8330: stepIndex(8330), i100: stepIndex(100), i2k: stepIndex(2000), big: stepIndex(1e9), none: stepIndex(0)};\nconsole.log(JSON.stringify(out));'
    r = subprocess.run([node, "-e", code], capture_output=True, text=True)
    import json
    o = json.loads(r.stdout) if r.returncode == 0 else {}
    check("node ran the helpers", bool(o), r.stderr)
    if o:
        check("step names read well (100 Hz, 6.25 kHz, 8.33 kHz, 12.5 kHz, 100 kHz)",
              o["names"] == ["100 Hz", "500 Hz", "1 kHz", "5 kHz", "6.25 kHz", "8.33 kHz", "10 kHz", "12.5 kHz", "25 kHz", "50 kHz", "100 kHz"], o["names"])
        check("12.5 kHz is notch 7", o["i125"] == 7)
        check("8.33 kHz lands on its notch however it is stored", o["i833"] == 5 and o["i8330"] == 5)
        check("100 Hz is the first notch", o["i100"] == 0)
        check("an odd step lands on the nearest notch", o["i2k"] in (2, 3) and o["big"] == 10)
        check("no step at all falls back to 12.5 kHz", o["none"] == 7)

# ---- the phone layout (2.3.38): the PC slider is hidden there, so the phone layout has its own, right under the display ----
pjs = open(os.path.join(WEB, "phone.js"), encoding="utf-8").read()
pcss = open(os.path.join(WEB, "phone.css"), encoding="utf-8").read()
check("phone: a Step slider (phStep) with a notch per STEPS entry", re.search(r'id="phStep" min="0" max="%d"' % (n - 1), pjs))
check("phone: Down / Up and Step sit right under the display, not in the bottom block",
      'lcd.insertAdjacentElement("afterend", tune)' in pjs and pjs.index('id="phStep"') < pjs.index('id = "phCtl"') and 'data-hold="down"' in pjs[:pjs.index('id = "phCtl"')])
check("phone: the hold-to-repeat Down / Up still work from their new place", '"#phTune [data-hold]"' in pjs)
check("phone: the app moves both sliders and listens to both", 'id !== "sStepSl" && t.id !== "phStep"' in js and '["sStepSl", "phStep"]' in js)
check("phone: the layout keeps the slider in step with the radio", "renderStepSlider(viewStep())" in pjs)
check("phone: the Step block is hidden off the radio page and on the PC", '#phTune, #phToPhone { display: none; }' in pcss and 'body.phone:not([data-pp="radio"]) #phTune' in pcss)
check("phone: the slider is the full width of the screen", ".ph-step > input" in pcss and 'grid-template-areas: "lab out" "rng rng"' in pcss)

def _ver():
    m = re.search(r'^VERSION = "(\d+)\.(\d+)\.(\d+)"', open(os.path.join(ROOT, "andysdr", "config.py")).read(), re.M)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
check("version raised (STEP slider came in 2.3.37, the phone one in 2.3.38)", _ver() >= (2, 3, 38), _ver())
print("all passed" if ok else "FAILED")
sys.exit(0 if ok else 1)
