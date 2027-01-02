import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import checker


def candle(time, open_, close):
    return {"time": time, "open": open_, "high": max(open_, close),
            "low": min(open_, close), "close": close}


# --- parsing: every format a user actually pastes ---
parsed = checker.parse_signal_lines("""
BLUE FISH PRIME — FUTURE SIGNAL
Avoid Below 80%
USDMXN-OTC,10:15 M1 CALL
BRLUSD_otc 10:16 PUT
EURUSD 10:17 CALL
10:18 USDINR-OTC PUT
USDMXN-OTC,10:15 M1 CALL
this is not a signal
━━━━━━━━━━
Total: 5
""")
assert [s["asset"] for s in parsed["signals"]] == [
    "USDMXN_otc", "BRLUSD_otc", "EURUSD", "USDINR_otc", "USDMXN_otc"], parsed
assert parsed["signals"][1]["direction"] == "PUT"
assert parsed["duplicates"] == 1, parsed
assert len(parsed["invalid"]) == 1 and parsed["invalid"][0]["line"] == 9, parsed
assert parsed["ignored"] >= 4, parsed

# --- judging: M1 win, MTG1 win, loss, doji, pending, no-data, gap ---
candles = {"USDMXN_otc": [
    candle("10:15", 1.0, 1.1),   # CALL wins M1
    candle("10:16", 1.1, 1.2),   # PUT loses M1...
    candle("10:17", 1.2, 1.1),   # ...wins MTG1
    candle("10:18", 1.1, 1.0),   # CALL loses M1...
    candle("10:19", 1.0, 0.9),   # ...and MTG1 -> LOSS
    candle("10:20", 0.9, 0.9),   # DOJI verbatim
    # 10:21 missing (hole), 10:22 present
    candle("10:22", 0.9, 0.8),
]}
out = checker.check_list([
    {"asset": "USDMXN-OTC", "time": "10:15", "direction": "CALL"},
    {"asset": "USDMXN_otc", "time": "10:16", "direction": "PUT"},
    {"asset": "USDMXN_otc", "time": "10:18", "direction": "CALL"},
    {"asset": "USDMXN_otc", "time": "10:20", "direction": "CALL"},
    {"asset": "USDMXN_otc", "time": "10:21", "direction": "CALL"},  # hole
    {"asset": "USDMXN_otc", "time": "10:22", "direction": "CALL"},  # M1 loss, MTG pending
    {"asset": "USDMXN_otc", "time": "23:59", "direction": "PUT"},   # future
    {"asset": "NOPE_otc", "time": "10:15", "direction": "CALL"},    # unknown asset
    {"asset": "USDMXN_otc", "time": "99:99", "direction": "CALL"},  # invalid
], candles)
got = [(r["result"], r["stage"]) for r in out["results"]]
assert got == [("WIN", "M1"), ("WIN", "MTG1"), ("LOSS", "MTG1"),
               ("DOJI", "M1"), ("NO DATA", None), ("PENDING", None),
               ("PENDING", None), ("NO DATA", None), ("INVALID", None)], got
assert out["total"] == 9 and out["win"] == 2 and out["loss"] == 1, out
assert out["doji"] == 1 and out["nodata"] == 2 and out["pending"] == 2, out
assert out["invalid"] == 1 and out["accuracy"] == 66.7, out  # doji/pending excluded

# MTG1 gap: next candle exists but is not the next minute -> NO DATA, not a guess
gap = checker.check_list(
    [{"asset": "USDMXN_otc", "time": "10:15", "direction": "PUT"}],
    {"USDMXN_otc": [candle("10:15", 1.0, 1.1), candle("10:17", 1.1, 1.0)]})
assert gap["results"][0]["result"] == "NO DATA", gap

# empty input is a clean zero, not a crash
empty = checker.check_list([], {})
assert empty["total"] == 0 and empty["accuracy"] == 0, empty
assert checker.parse_signal_lines("")["signals"] == []

print("CHECKER TESTS PASS")

# --- Non-MTG mode: M1 candle only decides, no martingale rescue ---
non = checker.check_list([
    {"asset": "USDMXN_otc", "time": "10:15", "direction": "CALL"},  # M1 win
    {"asset": "USDMXN_otc", "time": "10:16", "direction": "PUT"},   # M1 loss (MTG would win)
    {"asset": "USDMXN_otc", "time": "10:20", "direction": "CALL"},  # DOJI
    {"asset": "USDMXN_otc", "time": "10:22", "direction": "CALL"},  # M1 loss, no pending wait
], candles, mtg=0)
got = [(r["result"], r["stage"]) for r in non["results"]]
assert got == [("WIN", "M1"), ("LOSS", "M1"), ("DOJI", "M1"), ("LOSS", "M1")], got
assert non["mtg"] == 0 and non["mode"] == "NON-MTG" and non["pending"] == 0, non
assert non["accuracy"] == 33.3, non
# same list in MTG mode rescues 10:16 and waits on 10:22
mtg_out = checker.check_list([
    {"asset": "USDMXN_otc", "time": "10:16", "direction": "PUT"},
    {"asset": "USDMXN_otc", "time": "10:22", "direction": "CALL"},
], candles, mtg=1)
assert [(r["result"], r["stage"]) for r in mtg_out["results"]] == [
    ("WIN", "MTG1"), ("PENDING", None)], mtg_out
assert mtg_out["mode"] == "MTG1"
print("NON-MTG MODE OK")
