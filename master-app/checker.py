"""Robust signal-list checker for the BLUE FISH PRIME master app.

Standalone on purpose: the app's engine/server/UI can import this without
duplicating parsing or result logic.

Accepted line formats (case-insensitive), e.g.:
    USDMXN-OTC,10:15 M1 CALL
    USDMXN_otc 10:15 CALL
    EURUSD 10:15 PUT
    10:15 USDMXN-OTC CALL

Rules (same as the Telegram bot checker):
- MTG1-aware: M1 loss may still win on the next candle.
- DOJI is written verbatim when close == open; never DRAW.
- Accuracy = WIN / (WIN + LOSS); DOJI, NO DATA and PENDING are excluded.
- A result is never guessed: a missing deciding candle is NO DATA, and a
  signal whose deciding candle has not arrived yet is PENDING.
"""
from __future__ import annotations

import re
from collections import Counter

_TIME = r"([01]\d|2[0-3]):([0-5]\d)"
_ASSET = r"([A-Za-z]{3,12}(?:[/_-]?(?:OTC|otc))?|[A-Za-z]{3,6}/[A-Za-z]{3,6})"
_DIR = r"(CALL|PUT|BUY|SELL|UP|DOWN)"
_PATTERNS = (
    re.compile(rf"^\W*{_ASSET}\W+{_TIME}\b.*?\b{_DIR}\b", re.I),
    re.compile(rf"^\W*{_TIME}\b.*?\b{_ASSET}\b.*?\b{_DIR}\b", re.I),
)
# Lines that are list furniture, not signals and not user errors.
_IGNORE = re.compile(
    r"(blue fish|little matrix|future signal|avoid below|total|accuracy|"
    r"win\s*[:=]|loss\s*[:=]|filtered|signal list|^\W*━|^\W*[-=_]{3,}\W*$|"
    r"^\d{4}-\d{2}-\d{2}$|^\d{2}[./-]\d{2}[./-]\d{4}$)",
    re.I,
)


def normalize_asset(raw: str) -> str:
    """USDMXN-OTC / usdmxn_otc -> USDMXN_otc; EUR/USD -> EURUSD."""
    a = str(raw).strip().upper().replace("/", "")
    a = re.sub(r"[-_]OTC$", "_otc", a)
    return a


def normalize_direction(raw: str) -> str:
    d = str(raw).strip().upper()
    if d in ("CALL", "BUY", "UP"):
        return "CALL"
    if d in ("PUT", "SELL", "DOWN"):
        return "PUT"
    raise ValueError(f"bad_direction: {raw!r}")


def parse_signal_lines(text: str) -> dict:
    """Parse pasted text. Returns signals + invalid lines (never drops silently)."""
    signals, invalid, ignored = [], [], 0
    for lineno, raw in enumerate(str(text or "").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        hit = None
        for pat in _PATTERNS:
            m = pat.search(line)
            if not m:
                continue
            groups = m.groups()
            if pat is _PATTERNS[0]:
                asset, hh, mm, direction = groups
            else:
                hh, mm, asset, direction = groups
            hit = {
                "asset": normalize_asset(asset),
                "time": f"{hh}:{mm}",
                "direction": normalize_direction(direction),
            }
            break
        if hit:
            signals.append(hit)
        elif _IGNORE.search(line):
            ignored += 1
        else:
            invalid.append({"line": lineno, "text": line})
    dupes = sum(n - 1 for n in Counter(
        (s["asset"], s["time"], s["direction"]) for s in signals).values() if n > 1)
    return {"signals": signals, "invalid": invalid,
            "ignored": ignored, "duplicates": dupes}


def _colour(candle) -> int:
    return 1 if candle["close"] > candle["open"] else (
        -1 if candle["close"] < candle["open"] else 0)


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def check_list(signals, candles_by_asset) -> dict:
    """Judge signals MTG1-aware. Input order is preserved.

    candles_by_asset: {asset: [{time, open, high, low, close}, ...]} for the
    checked date, in time order. Asset keys are matched after normalization,
    so USDMXN-OTC signals find USDMXN_otc candles.
    """
    books = {}
    for asset, candles in (candles_by_asset or {}).items():
        ordered = sorted(candles or [], key=lambda c: c["time"])
        books[normalize_asset(asset)] = (
            ordered, {c["time"]: i for i, c in enumerate(ordered)})

    results = []
    counts = Counter()
    for raw in signals or []:
        try:
            sig = {"asset": normalize_asset(raw["asset"]),
                   "time": str(raw["time"]),
                   "direction": normalize_direction(raw["direction"])}
            if not re.fullmatch(_TIME, sig["time"]):
                raise ValueError("bad_time")
        except Exception:
            results.append({**(raw if isinstance(raw, dict) else {}),
                            "result": "INVALID", "stage": None})
            counts["invalid"] += 1
            continue

        candles, index = books.get(sig["asset"], ([], {}))
        i = index.get(sig["time"])
        result = stage = None
        if i is None:
            # Future minute on a day that is still filling = PENDING, a hole
            # inside the available range = NO DATA. Never guess either way.
            last = candles[-1]["time"] if candles else None
            result = "PENDING" if last and _minutes(sig["time"]) > _minutes(last) \
                else "NO DATA"
        else:
            want = 1 if sig["direction"] == "CALL" else -1
            for step, j in enumerate((i, i + 1)):
                if j >= len(candles):
                    result = "PENDING"  # MTG1 candle has not arrived yet
                    break
                if j > i and _minutes(candles[j]["time"]) != _minutes(sig["time"]) + 1:
                    result = "NO DATA"  # gap: next candle is not the MTG1 candle
                    break
                col = _colour(candles[j])
                if col == 0:
                    result, stage = "DOJI", ("M1" if step == 0 else "MTG1")
                    break
                if col == want:
                    result, stage = "WIN", ("M1" if step == 0 else "MTG1")
                    break
                if step == 1:
                    result, stage = "LOSS", "MTG1"
        results.append({**sig, "result": result, "stage": stage})
        counts[result.lower().replace(" ", "")] += 1

    win, loss = counts["win"], counts["loss"]
    return {
        "results": results,
        "total": len(results),
        "win": win,
        "loss": loss,
        "doji": counts["doji"],
        "nodata": counts["nodata"],
        "pending": counts["pending"],
        "invalid": counts["invalid"],
        "accuracy": round(100 * win / (win + loss), 1) if win + loss else 0,
    }
