"""Pure-Python tests (no Flask or database needed):  python tests/test_monitor_core.py   or   pytest"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from monitor_core import build, pct, tone

REG = {("CABANGAN", "ANONANG"): 666, ("CABANGAN", "APO-APO"): 519, ("CABANGAN", "arew"): 905, ("BOTOLAN", "B1"): 100, ("-", "-"): 4}
SC = {("CABANGAN", "ANONANG"): 1, ("BOTOLAN", "B1"): 80}
DAY = {("CABANGAN", "ANONANG"): 1}
DUP = {("CABANGAN", "ANONANG"): 2, ("ZAMBALES", "NEW"): 1}      # a barangay that only has a duplicate

def test_totals_and_percentages():
    munis, brg, tot = build(REG, SC, DAY, DUP)
    c = {m["name"]: m for m in munis}["CABANGAN"]
    assert (c["reg"], c["sc"], c["un"], c["day"], c["dup"]) == (2090, 1, 2089, 1, 2) and c["pct"] == 0.05 and c["upct"] == 99.95 and c["barangays"] == 3
    assert (tot["reg"], tot["sc"], tot["un"], tot["dup"]) == (2194, 81, 2113, 3) and tot["pct"] == 3.69

def test_alphabetical_and_unknown_last():
    munis, brg, _ = build(REG, SC, DAY, DUP)
    assert [m["name"] for m in munis] == ["BOTOLAN", "CABANGAN", "ZAMBALES", "-"]
    assert [r["name"] for r in brg["CABANGAN"]] == ["ANONANG", "APO-APO", "arew"]     # case-insensitive order

def test_no_division_by_zero_and_empty():
    munis, brg, tot = build({}, {}, {}, {})
    assert munis == [] and brg == {} and tot["pct"] == 0.0 and tot["upct"] == 0.0
    m, _, t = build({}, {}, {}, {("X", "Y"): 3}); assert m[0]["pct"] == 0.0 and m[0]["upct"] == 0.0 and m[0]["dup"] == 3

def test_scanned_never_exceeds_registered_in_display():
    m, _, _ = build({("A", "B"): 10}, {("A", "B"): 12}, {}, {})
    assert m[0]["pct"] == 100.0 and m[0]["un"] == 0

def test_tone_thresholds_and_helpers():
    assert [tone(x) for x in (0, 29.99, 30, 69.99, 70, 100)] == ["low", "low", "mid", "mid", "good", "good"]
    assert pct(1, 3) == 33.33 and pct(5, 0) == 0.0

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"): fn(); print("ok  ", name)
