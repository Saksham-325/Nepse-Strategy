"""Multi-window breakout / breakdown detection (Premium Services).

Precise rules (Alex 2026-12-27: not only 60 days, data and result
must be exact):

- Windows: 20 / 60 / 120 / 250 trading days (250D is about 1 year).
  A window only counts when that many PRIOR candles exist, so a
  "120D breakout" is never computed from 90 days of history.
- Level: highest high (breakout) / lowest low (breakdown) of the
  prior window, EXCLUDING the event day itself.
- Event: a daily CLOSE beyond the level by at least 0.3% (an
  intraday wick through the level is not a breakout), where the
  previous close was still inside the range (a fresh cross, not a
  stock that has been above the level for weeks).
- Only events from the last 10 trading sessions are shown, with
  their current status: Fresh, Holding, Retest Holding, Extended
  (too far to chase) or False (closed back inside the range).
- Volume confirmation: event-day volume vs the prior 20-day
  average volume (event day excluded).
- Input candles must be bonus/right-ADJUSTED (see adjusted.py) so
  a corporate-action gap never creates a fake level; the latest
  candle is unscaled, so levels stay at real traded prices.
- Strength score is a transparent 0-100 sum (window length +
  volume + distance + holding behaviour), never a probability
  and never a guarantee.
"""
import statistics

WINDOWS = (20, 60, 120, 250)
EVENT_LOOKBACK = 10          # show events from the last 10 sessions
MIN_BEYOND_PCT = 0.3         # close must clear the level by 0.3%
EXTENDED_PCT = 8.0           # further than this = do not chase
RETEST_BAND_PCT = 2.0        # within this of the level = retest zone
MIN_AVG_VOLUME = 500         # liquidity floor (20-day average)


def _pct(part, whole):
    return (part / whole * 100) if whole else 0.0


def _event_for_window(candles, window, direction):
    """Latest fresh cross of the prior-`window` range in the last
    EVENT_LOOKBACK sessions, or None."""
    n = len(candles)
    found = None
    failed = False
    for idx in range(max(window, n - EVENT_LOOKBACK), n):
        prior = candles[idx - window:idx]
        if direction == "up":
            level = max(c["high"] for c in prior)
            crossed = (candles[idx]["close"] > level * (1 + MIN_BEYOND_PCT / 100)
                       and candles[idx - 1]["close"] <= level)
            back_inside = (found is not None
                           and candles[idx]["close"] <= found["level"])
        else:
            level = min(c["low"] for c in prior)
            crossed = (candles[idx]["close"] < level * (1 - MIN_BEYOND_PCT / 100)
                       and candles[idx - 1]["close"] >= level)
            back_inside = (found is not None
                           and candles[idx]["close"] >= found["level"])
        if back_inside:
            failed = True
        # Keep the FIRST cross of a move: a second strong day makes a
        # new high, but the breakout level/date must stay the original
        # one or distance/Extended status resets every day. Only a
        # fresh cross after a failure replaces the event.
        if crossed and (found is None or failed):
            found = {"index": idx, "window": window, "level": level}
            failed = False
    return found


def _detail(candles, direction):
    n = len(candles)
    if n < WINDOWS[0] + 1:
        return None
    avg_vol20 = statistics.mean(c["volume"] or 0 for c in candles[-21:-1])
    if avg_vol20 < MIN_AVG_VOLUME:
        return None
    events = [e for e in (_event_for_window(candles, w, direction)
                          for w in WINDOWS) if e]
    if not events:
        return None
    # Longest window broken is the headline; same-day shorter windows
    # are listed as confluence.
    chosen = max(events, key=lambda e: (e["window"], e["index"]))
    idx, window, level = chosen["index"], chosen["window"], chosen["level"]
    windows_broken = sorted(e["window"] for e in events
                            if e["index"] == idx)
    close = candles[-1]["close"]
    days_since = n - 1 - idx
    if direction == "up":
        distance_pct = _pct(close - level, level)
        back_inside = close <= level
        retest_touch = any(c["low"] <= level * 1.01
                           for c in candles[idx + 1:])
    else:
        distance_pct = _pct(level - close, level)
        back_inside = close >= level
        retest_touch = any(c["high"] >= level * 0.99
                           for c in candles[idx + 1:])
    if back_inside:
        status = "False Breakout" if direction == "up" else "False Breakdown"
    elif distance_pct > EXTENDED_PCT:
        status = "Extended"
    elif days_since == 0:
        status = "Fresh"
    elif retest_touch or distance_pct <= RETEST_BAND_PCT:
        status = "Retest Holding" if direction == "up" else "Retest Rejecting"
    else:
        status = "Holding"
    prior_vols = [c["volume"] or 0 for c in candles[max(0, idx - 20):idx]]
    event_avg_vol = statistics.mean(prior_vols) if prior_vols else 0
    volume_ratio = ((candles[idx]["volume"] or 0) / event_avg_vol
                    if event_avg_vol else 0)
    volume_label = ("Confirmed" if volume_ratio >= 1.5 else
                    "Moderate" if volume_ratio >= 1.0 else "Weak")
    # Transparent strength score (not a probability).
    score = {20: 10, 60: 20, 120: 30, 250: 40}[window]
    score += min(25, volume_ratio / 2 * 25)
    score += (15 if 0.5 <= distance_pct <= 5 else
              5 if distance_pct > EXTENDED_PCT else 10)
    score += {"Fresh": 8, "Holding": min(20, 8 + days_since * 3),
              "Retest Holding": 20, "Retest Rejecting": 20,
              "Extended": 10}.get(status, 0)
    if back_inside:
        score = min(score, 35)
    score = round(max(0, min(100, score)))
    strength = "Strong" if score >= 70 else "Moderate" if score >= 50 else "Weak"
    reasons = [
        f"{window}D range {'high' if direction == 'up' else 'low'} "
        f"Rs.{level:,.1f} broken on close",
        f"event volume {volume_ratio:.1f}x the prior 20-day average",
        f"{status.lower()}, {distance_pct:.1f}% "
        f"{'above' if direction == 'up' else 'below'} the level",
    ]
    if len(windows_broken) > 1:
        reasons.append("windows broken together: "
                       + "/".join(f"{w}D" for w in windows_broken))
    if direction == "up":
        action = ("Avoid — failed breakout" if back_inside else
                  "Do not chase — extended" if status == "Extended" else
                  "Buy Watch — retest holds" if status == "Retest Holding" else
                  "Buy Watch — hold above level" if volume_label != "Weak" else
                  "Wait — weak volume, needs confirmation")
    else:
        action = ("Reclaimed — watch, not a breakdown" if back_inside else
                  "Avoid / Exit Watch — extended down" if status == "Extended" else
                  "Avoid / Exit Watch — retest rejecting"
                  if status == "Retest Rejecting" else
                  "Avoid / Exit Watch")
    return {
        "direction": direction,
        "window": window,
        "windows_broken": windows_broken,
        "level": round(level, 2),
        "event_date": str(candles[idx]["date"])[:10],
        "event_close": round(candles[idx]["close"], 2),
        "days_since": days_since,
        "distance_pct": round(distance_pct, 2),
        "status": status,
        "volume_ratio": round(volume_ratio, 2),
        "volume_label": volume_label,
        "score": score,
        "strength": strength,
        "action": action,
        "reasons": reasons,
        "invalidation": round(level, 2),
    }


def breakout_events(candles):
    """Return (breakout_detail, breakdown_detail) for adjusted
    candles, each a dict or None."""
    return _detail(candles, "up"), _detail(candles, "down")
