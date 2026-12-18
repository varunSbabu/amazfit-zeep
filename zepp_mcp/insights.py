"""Cross-metric analysis: one table of days, then comparisons, recovery
checks, correlations, sleep regularity and plan targets built on it.

Everything here is DERIVED from Zepp's own daily, nightly and per-workout
figures, and every result says so. Nothing here fetches: the server hands
in decoded rows, which keeps all of this testable without a network.

Dates follow the rest of the server: a night belongs to the morning it
ended, so "sleep on the 15th" is the night of the 14th into the 15th.
"""

from __future__ import annotations

import datetime as dt
import statistics
from typing import Any

# -- the daily table ---------------------------------------------------------

# name: (description, higher_is_better or None when neither is better)
DAILY_FIELDS: dict[str, tuple[str, bool | None]] = {
    "steps": ("steps that day", True),
    "sleep_minutes": ("minutes asleep the night before", True),
    "deep_sleep_minutes": ("deep sleep minutes the night before", True),
    "rem_sleep_minutes": ("REM sleep minutes the night before", True),
    "sleep_score": ("the watch's sleep score for the night before", True),
    "sleep_efficiency_percent": ("asleep / in bed, the night before", True),
    "bedtime_minutes": ("sleep onset, minutes from midnight (negative = "
                        "before midnight)", None),
    "wake_minutes": ("wake time, minutes from midnight", None),
    "resting_heart_rate": ("sleeping resting heart rate, bpm", False),
    "readiness": ("the watch's readiness score that morning", True),
    "hrv": ("overnight HRV (RMSSD), ms", True),
    "respiratory_rate": ("average breaths per minute, mostly asleep", None),
    "stress": ("average all-day stress, 0-100", False),
    "body_charge": ("the day's highest Body Charge, 0-100", True),
    "pai": ("rolling 7-day PAI", True),
    "workout_minutes": ("minutes of recorded workouts that day", None),
    "exercise_load": ("total exercise load of that day's workouts", None),
    "strength_sets": ("strength sets logged that day", None),
}

NOT_CARDIO_FAMILIES = {"strength", "mind_body"}
AUTO_DETECTED = "auto_detected_activity"


def _minutes_from_midnight(stamp: str | None, day: str) -> int | None:
    """Minutes from midnight at the start of `day`, in the stamp's own
    offset. 23:20 the evening before comes out as -40."""
    if not stamp:
        return None
    try:
        when = dt.datetime.fromisoformat(stamp)
        midnight = dt.datetime.fromisoformat(day).replace(tzinfo=when.tzinfo)
    except ValueError:
        return None
    return round((when - midnight).total_seconds() / 60)


def clock(minutes: float | None) -> str | None:
    """-40 -> "23:20", 36 -> "00:36"."""
    if minutes is None:
        return None
    whole = round(minutes) % 1440
    return f"{whole // 60:02d}:{whole % 60:02d}"


def workout_kind(workout: dict[str, Any]) -> str:
    """strength, cardio or auto_detected."""
    if workout.get("sport") == AUTO_DETECTED:
        return "auto_detected"
    if workout.get("sport_family") in NOT_CARDIO_FAMILIES:
        return "strength" if workout.get("sport_family") == "strength" else "other"
    return "cardio"


def workout_minutes(workout: dict[str, Any]) -> float:
    summary = workout.get("summary") or {}
    seconds = summary.get("moving_time_seconds") or workout.get("elapsed_seconds") or 0
    return float(seconds) / 60


def daily_table(start: str, end: str, *, days: list[dict[str, Any]] = (),
                nights: list[dict[str, Any]] = (),
                readiness: list[dict[str, Any]] = (),
                stress: list[dict[str, Any]] = (),
                pai: list[dict[str, Any]] = (),
                body_charge: list[dict[str, Any]] = (),
                respiratory: list[dict[str, Any]] = (),
                workouts: list[dict[str, Any]] = ()) -> dict[str, dict[str, Any]]:
    """One row per date in start..end. A value the watch did not give is
    absent, never zero."""
    first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    table: dict[str, dict[str, Any]] = {}
    day = first
    while day <= last:
        table[day.isoformat()] = {"date": day.isoformat()}
        day += dt.timedelta(days=1)

    def put(date: object, key: str, value: object) -> None:
        row = table.get(str(date)[:10])
        if row is not None and isinstance(value, (int, float)) \
                and not isinstance(value, bool):
            row[key] = value

    for d in days:
        if d.get("steps"):
            put(d.get("date"), "steps", d["steps"])
    for n in nights:
        if n.get("status") != "ok":
            continue
        date = n["date"]
        put(date, "sleep_minutes", n.get("total_asleep_minutes"))
        put(date, "deep_sleep_minutes", n.get("deep_minutes"))
        put(date, "rem_sleep_minutes", n.get("rem_minutes"))
        put(date, "sleep_score", n.get("sleep_score"))
        put(date, "sleep_efficiency_percent", n.get("sleep_efficiency_percent"))
        put(date, "resting_heart_rate", n.get("resting_heart_rate_bpm"))
        put(date, "bedtime_minutes", _minutes_from_midnight(n.get("start_local"), date))
        put(date, "wake_minutes", _minutes_from_midnight(n.get("end_local"), date))
    for r in readiness:
        put(r.get("date"), "readiness", r.get("readiness_score"))
        put(r.get("date"), "hrv", r.get("sleep_hrv_rmssd_ms"))
    for s in stress:
        put(s.get("date"), "stress", s.get("avg"))
    for p in pai:
        put(p.get("date"), "pai", p.get("pai_7_day"))
    for b in body_charge:
        put(b.get("date"), "body_charge", b.get("max"))
    for r in respiratory:
        put(r.get("date"), "respiratory_rate", r.get("avg"))
    for w in workouts:
        date = (w.get("start_local") or "")[:10]
        row = table.get(date)
        if row is None:
            continue
        row["workout_minutes"] = round(row.get("workout_minutes", 0) + workout_minutes(w), 1)
        row.setdefault("workouts", []).append(workout_kind(w))
        load = (w.get("summary") or {}).get("exercise_load")
        if isinstance(load, (int, float)):
            row["exercise_load"] = row.get("exercise_load", 0) + load
        sets = ((w.get("strength") or {}).get("sets") or {}).get("sets_recorded")
        if sets:
            row["strength_sets"] = row.get("strength_sets", 0) + sets
    return table


def _values(rows: list[dict[str, Any]], key: str) -> list[float]:
    return [float(r[key]) for r in rows if isinstance(r.get(key), (int, float))]


def _mean(values: list[float], digits: int = 1) -> float | None:
    return round(statistics.fmean(values), digits) if values else None


# -- one period, and two compared ------------------------------------------

def snapshot(table: dict[str, dict[str, Any]], start: str, end: str) -> dict[str, Any]:
    rows = [r for d, r in table.items() if start <= d <= end]
    kinds = [k for r in rows for k in r.get("workouts", [])]
    pai_rows = [r for r in rows if isinstance(r.get("pai"), (int, float))]
    out: dict[str, Any] = {
        "days": len(rows),
        "avg_daily_steps": _mean(_values(rows, "steps"), 0),
        "avg_sleep_minutes": _mean(_values(rows, "sleep_minutes")),
        "avg_deep_sleep_minutes": _mean(_values(rows, "deep_sleep_minutes")),
        "avg_rem_sleep_minutes": _mean(_values(rows, "rem_sleep_minutes")),
        "avg_sleep_score": _mean(_values(rows, "sleep_score")),
        "avg_sleep_efficiency_percent": _mean(_values(rows, "sleep_efficiency_percent")),
        "avg_bedtime_minutes": _mean(_values(rows, "bedtime_minutes"), 0),
        "avg_resting_heart_rate": _mean(_values(rows, "resting_heart_rate")),
        "avg_readiness": _mean(_values(rows, "readiness")),
        "avg_hrv": _mean(_values(rows, "hrv")),
        "avg_stress": _mean(_values(rows, "stress")),
        "pai_at_end": pai_rows[-1]["pai"] if pai_rows else None,
        "workouts": sum(1 for k in kinds if k != "auto_detected"),
        "strength_sessions": kinds.count("strength"),
        "cardio_sessions": kinds.count("cardio"),
        "auto_detected_activities": kinds.count("auto_detected"),
        "workout_minutes": round(sum(_values(rows, "workout_minutes"))),
        "exercise_load": round(sum(_values(rows, "exercise_load"))),
        "nights_recorded": len(_values(rows, "sleep_minutes")),
    }
    out["avg_bedtime"] = clock(out["avg_bedtime_minutes"])
    return out


# higher_is_better per snapshot key; None = report the change, judge nothing.
_DIRECTION: dict[str, bool | None] = {
    "avg_daily_steps": True, "avg_sleep_minutes": True,
    "avg_deep_sleep_minutes": True, "avg_rem_sleep_minutes": True,
    "avg_sleep_score": True, "avg_sleep_efficiency_percent": True,
    "avg_bedtime_minutes": False, "avg_resting_heart_rate": False,
    "avg_readiness": True, "avg_hrv": True, "avg_stress": False,
    "pai_at_end": True, "workouts": True, "strength_sessions": True,
    "cardio_sessions": True, "workout_minutes": True, "exercise_load": None,
}


def compare(current: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    """Change per metric, and whether it moved the better way. A change
    under 3% (or under 5 minutes of bedtime) counts as about the same."""
    changes: dict[str, Any] = {}
    better: list[str] = []
    worse: list[str] = []
    for key, higher in _DIRECTION.items():
        now, before = current.get(key), previous.get(key)
        if not isinstance(now, (int, float)) or not isinstance(before, (int, float)):
            continue
        delta = round(now - before, 1)
        entry: dict[str, Any] = {"current": now, "previous": before, "change": delta}
        if before:
            entry["change_percent"] = round(delta / abs(before) * 100, 1)
        small = abs(delta) < 5 if key == "avg_bedtime_minutes" else (
            abs(entry.get("change_percent", 100)) < 3 if before else delta == 0)
        if higher is None:
            entry["verdict"] = "no_judgement"
        elif small:
            entry["verdict"] = "about_the_same"
        else:
            improved = (delta > 0) == higher
            entry["verdict"] = "better" if improved else "worse"
            (better if improved else worse).append(key)
        if key == "avg_bedtime_minutes":
            entry["current_clock"] = clock(now)
            entry["previous_clock"] = clock(before)
            if not small:
                entry["note"] = f"{abs(round(delta))} minutes " + (
                    "later" if delta > 0 else "earlier")
        changes[key] = entry
    return {"changes": changes, "better": better, "worse": worse}


# -- recovery ----------------------------------------------------------------

def _baseline(values: list[float]) -> dict[str, Any] | None:
    if len(values) < 7:
        return None
    return {"mean": round(statistics.fmean(values), 1),
            "sd": round(statistics.stdev(values), 1), "days": len(values)}


def recovery(today: dict[str, Any], history: list[dict[str, Any]],
             acute_load: float, chronic_weekly_load: float | None) -> dict[str, Any]:
    """Compare one morning with the person's own recent normal.

    The bands are deliberately plain: a signal is "off" when it sits more
    than one standard deviation on the bad side of the person's own
    baseline. Readiness uses the watch's own score bands.
    """
    signals: list[dict[str, Any]] = []
    flags = goods = 0

    def judge(key: str, label: str, unit: str, higher_better: bool,
              min_gap: float) -> None:
        nonlocal flags, goods
        value = today.get(key)
        base = _baseline(_values(history, key))
        if not isinstance(value, (int, float)):
            signals.append({"signal": label, "status": "no_reading"})
            return
        entry: dict[str, Any] = {"signal": label, "today": value, "unit": unit}
        if base is None:
            entry["status"] = "no_baseline"
            entry["note"] = "fewer than 7 earlier days to compare with"
            signals.append(entry)
            return
        entry["baseline"] = base
        gap = max(base["sd"], min_gap)
        diff = value - base["mean"]
        entry["vs_baseline"] = round(diff, 1)
        bad = -diff if higher_better else diff
        if bad > gap:
            entry["status"] = "worse_than_usual"
            flags += 1
        elif -bad > gap:
            entry["status"] = "better_than_usual"
            goods += 1
        else:
            entry["status"] = "normal"
        signals.append(entry)

    judge("hrv", "overnight HRV", "ms", True, 3)
    judge("resting_heart_rate", "resting heart rate", "bpm", False, 2)
    judge("respiratory_rate", "breathing rate", "breaths/min", False, 0.7)
    judge("sleep_minutes", "sleep duration", "minutes", True, 45)

    readiness = today.get("readiness")
    band = None
    if isinstance(readiness, (int, float)):
        band = ("low" if readiness < 65 else "fair" if readiness < 75
                else "good" if readiness < 85 else "high")
        signals.append({"signal": "readiness", "today": readiness, "band": band})
        if band == "low":
            flags += 1
        elif band == "high":
            goods += 1

    load: dict[str, Any] = {"last_7_days": round(acute_load)}
    if chronic_weekly_load:
        ratio = round(acute_load / chronic_weekly_load, 2)
        load.update({"weekly_average_previous_4_weeks": round(chronic_weekly_load),
                     "ratio": ratio,
                     "method": "derived: last 7 days of exercise load / the "
                               "weekly average of the 28 days before"})
        if ratio > 1.5:
            load["status"] = "sharp_increase"
            flags += 1
        elif ratio < 0.8:
            load["status"] = "lighter_than_usual"
        else:
            load["status"] = "steady"
    # Under 6 hours is a flag of its own, unless the sleep signal above
    # already counted the same night as worse than usual.
    sleep = today.get("sleep_minutes")
    short = isinstance(sleep, (int, float)) and sleep < 360
    sleep_flagged = any(s.get("signal") == "sleep duration"
                        and s.get("status") == "worse_than_usual" for s in signals)
    if short and not sleep_flagged:
        flags += 1

    if flags >= 2 or (isinstance(readiness, (int, float)) and readiness < 60):
        verdict = "take_it_easy"
        advice = ("Recovery signals are off. Keep today easy: a walk, light "
                  "cardio, mobility or rest.")
    elif flags == 0 and (goods >= 1 or (isinstance(readiness, (int, float))
                                        and readiness >= 80)):
        verdict = "go_hard"
        advice = "Recovery looks good. A good day for heavy lifting or intervals."
    else:
        verdict = "normal_session"
        advice = ("Recovery is about normal. Train as planned, without "
                  "chasing a personal best.")
    reasons = [f"{s['signal']}: {s['status'].replace('_', ' ')}" for s in signals
               if s.get("status") in ("worse_than_usual", "better_than_usual")]
    if isinstance(readiness, (int, float)):
        reasons.append(f"readiness {readiness} ({band})")
    if short:
        reasons.append(f"short night: {round(sleep)} minutes asleep")
    if load.get("status") == "sharp_increase":
        reasons.append("training load jumped compared with the last 4 weeks")
    return {"verdict": verdict, "advice": advice, "reasons": reasons,
            "signals": signals, "training_load": load,
            "method": "derived: each signal compared with the person's own "
                      "mean and standard deviation over the previous days; "
                      "not a medical assessment"}


# -- correlation -------------------------------------------------------------

def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def correlate(table: dict[str, dict[str, Any]], x: str, y: str,
              lag_days: int = 0) -> dict[str, Any]:
    """How y moves with x, pairing x on a date with y `lag_days` later."""
    pairs: list[tuple[str, float, float]] = []
    for date, row in sorted(table.items()):
        target = (dt.date.fromisoformat(date) + dt.timedelta(days=lag_days)).isoformat()
        other = table.get(target)
        if other is None:
            continue
        a, b = row.get(x), other.get(y)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            pairs.append((date, float(a), float(b)))
    out: dict[str, Any] = {"x": x, "y": y, "lag_days": lag_days, "pairs": len(pairs)}
    if len(pairs) < 10:
        out["status"] = "too_few_days"
        out["note"] = (f"Only {len(pairs)} days have both values; at least 10 "
                       "are needed. Widen the date range.")
        return out
    xs = [p[1] for p in pairs]
    ys = [p[2] for p in pairs]
    if len(set(xs)) < 2 or len(set(ys)) < 2:
        out["status"] = "no_variation"
        out["note"] = "One of the two values never changes in this range."
        return out
    pearson = statistics.correlation(xs, ys)
    spearman = statistics.correlation(_ranks(xs), _ranks(ys))
    size = abs(spearman)
    strength = ("none" if size < 0.1 else "weak" if size < 0.3
                else "moderate" if size < 0.5 else "strong")
    # The plain-language half: y when x was low against when x was high.
    ordered = sorted(pairs, key=lambda p: p[1])
    third = max(1, len(ordered) // 3)
    low, high = ordered[:third], ordered[-third:]
    out.update({
        "status": "ok",
        "spearman_r": round(spearman, 2),
        "pearson_r": round(pearson, 2),
        "strength": strength,
        "direction": "none" if strength == "none" else (
            "same_way" if spearman > 0 else "opposite_ways"),
        "when_x_was_lowest_third": {
            "x_range": [min(p[1] for p in low), max(p[1] for p in low)],
            "avg_y": round(statistics.fmean(p[2] for p in low), 1), "days": len(low)},
        "when_x_was_highest_third": {
            "x_range": [min(p[1] for p in high), max(p[1] for p in high)],
            "avg_y": round(statistics.fmean(p[2] for p in high), 1), "days": len(high)},
        "method": "derived: Spearman rank correlation (robust to outliers), "
                  "with Pearson alongside, over days that have both values",
        "caution": "A correlation is not a cause. With under 30 days, or a "
                   "weak result, treat it as a hint to watch, not a finding."
                   if len(pairs) < 30 or size < 0.3 else
                   "A correlation is not a cause.",
    })
    return out


# -- sleep regularity --------------------------------------------------------

def regularity(table: dict[str, dict[str, Any]], target_minutes: float,
               bedtime_goal: int | None) -> dict[str, Any]:
    rows = [r for _, r in sorted(table.items()) if "sleep_minutes" in r]
    if len(rows) < 3:
        return {"status": "too_few_nights", "nights": len(rows)}
    onset = _values(rows, "bedtime_minutes")
    wake = _values(rows, "wake_minutes")
    asleep = _values(rows, "sleep_minutes")

    def spread(values: list[float]) -> dict[str, Any] | None:
        if len(values) < 3:
            return None
        return {"average": clock(statistics.fmean(values)),
                "earliest": clock(min(values)), "latest": clock(max(values)),
                "variation_minutes": round(statistics.stdev(values)),
                "average_minutes_from_midnight": round(statistics.fmean(values))}

    def weekend(row: dict[str, Any]) -> bool:
        # Nights into Saturday and Sunday mornings.
        return dt.date.fromisoformat(row["date"]).weekday() >= 5

    def midpoint(group: list[dict[str, Any]]) -> float | None:
        mids = [(r["bedtime_minutes"] + r["wake_minutes"]) / 2 for r in group
                if "bedtime_minutes" in r and "wake_minutes" in r]
        return statistics.fmean(mids) if mids else None

    weekdays = [r for r in rows if not weekend(r)]
    weekends = [r for r in rows if weekend(r)]
    shortfall = [max(0.0, target_minutes - m) for m in asleep]
    out: dict[str, Any] = {
        "status": "ok",
        "nights": len(rows),
        "sleep_onset": spread(onset),
        "wake_time": spread(wake),
        "time_asleep": {"average_minutes": round(statistics.fmean(asleep)),
                        "shortest": round(min(asleep)), "longest": round(max(asleep)),
                        "variation_minutes": round(statistics.stdev(asleep))},
        "target_minutes": target_minutes,
        "nights_meeting_target": sum(1 for m in asleep if m >= target_minutes),
        "sleep_debt_minutes": round(sum(shortfall)),
        "avg_shortfall_per_night_minutes": round(statistics.fmean(shortfall)),
        "nights_asleep_before_midnight": sum(1 for m in onset if m < 0),
    }
    if bedtime_goal is not None:
        out["bedtime_goal"] = clock(bedtime_goal)
        out["nights_asleep_by_goal"] = sum(1 for m in onset if m <= bedtime_goal)
    mid_week, mid_end = midpoint(weekdays), midpoint(weekends)
    if mid_week is not None and mid_end is not None:
        out["weekday_vs_weekend"] = {
            "weekday_nights": len(weekdays), "weekend_nights": len(weekends),
            "weekday_midpoint": clock(mid_week), "weekend_midpoint": clock(mid_end),
            "social_jetlag_minutes": round(abs(mid_end - mid_week)),
            "note": "Social jetlag is the gap between the middle of your sleep "
                    "on weekends and on weekdays; under an hour is usually "
                    "considered fine.",
        }
    variation = out["sleep_onset"]["variation_minutes"] if out["sleep_onset"] else None
    if variation is not None:
        out["consistency"] = ("very regular" if variation < 30 else "fairly regular"
                              if variation < 60 else "irregular")
    out["method"] = ("derived: sleep onset and wake times from each recorded "
                     "night; variation is the standard deviation")
    return out


# -- plan targets ------------------------------------------------------------

def plan_progress(table: dict[str, dict[str, Any]], start: str, end: str,
                  today: str, targets: dict[str, Any],
                  workouts: list[dict[str, Any]],
                  zone_minutes: dict[str, Any] | None) -> dict[str, Any]:
    rows = [r for d, r in sorted(table.items()) if start <= d <= end]
    finished = [r for r in rows if r["date"] < today]
    days_left = sum(1 for r in rows if r["date"] >= today)
    kinds = [workout_kind(w) for w in workouts]
    results: list[dict[str, Any]] = []

    def add(name: str, target: float, actual: float | None, met: bool,
            unit: str, **extra: Any) -> None:
        entry = {"target": name, "goal": target, "actual": actual, "unit": unit,
                 "met": met, **extra}
        results.append(entry)

    if targets.get("daily_steps"):
        goal = targets["daily_steps"]
        counted = [r for r in finished if "steps" in r]
        hit = sum(1 for r in counted if r["steps"] >= goal)
        avg = _mean(_values(counted, "steps"), 0)
        today_row = table.get(today, {})
        add("daily_steps", goal, avg, bool(counted) and hit == len(counted),
            "steps a day (average of finished days)",
            days_met=hit, days_counted=len(counted),
            today_so_far=today_row.get("steps") if start <= today <= end else None)
    for key, kind in (("strength_sessions", "strength"), ("cardio_sessions", "cardio")):
        if targets.get(key):
            goal = targets[key]
            done = kinds.count(kind)
            add(key, goal, done, done >= goal, "sessions",
                remaining=max(0, goal - done), days_left=days_left)
    if targets.get("cardio_minutes"):
        goal = targets["cardio_minutes"]
        done = round(sum(workout_minutes(w) for w in workouts
                         if workout_kind(w) == "cardio"))
        add("cardio_minutes", goal, done, done >= goal, "minutes",
            remaining=max(0, goal - done))
    if targets.get("zone2_minutes") and zone_minutes is not None:
        goal = targets["zone2_minutes"]
        done = zone_minutes.get("zone_2_minutes")
        add("zone2_minutes", goal, done, bool(done is not None and done >= goal),
            "minutes in heart-rate zone 2", remaining=max(0, goal - (done or 0)),
            note="zone 2 as the watch draws it; see zone_minutes for its bpm range")
    if targets.get("pai"):
        goal = targets["pai"]
        latest = [r["pai"] for r in rows if "pai" in r]
        value = latest[-1] if latest else None
        add("pai", goal, value, bool(value is not None and value >= goal),
            "PAI (rolling 7 days, latest value)")
    if targets.get("sleep_hours"):
        goal = targets["sleep_hours"]
        nights = _values(rows, "sleep_minutes")
        avg = round(statistics.fmean(nights) / 60, 2) if nights else None
        hit = sum(1 for m in nights if m >= goal * 60)
        add("sleep_hours", goal, avg, bool(nights) and hit == len(nights),
            "hours asleep a night (average)", nights_met=hit, nights_counted=len(nights))
    if targets.get("bedtime_minutes") is not None:
        goal = targets["bedtime_minutes"]
        onsets = _values(rows, "bedtime_minutes")
        hit = sum(1 for m in onsets if m <= goal)
        add("bedtime", clock(goal), clock(_mean(onsets, 0)) if onsets else None,
            bool(onsets) and hit == len(onsets), "asleep by (average sleep onset)",
            nights_met=hit, nights_counted=len(onsets))
    met = sum(1 for r in results if r["met"])
    return {"targets": results, "met": met, "of": len(results), "days_left": days_left}


# -- heart-rate zones across workouts ------------------------------------------

ZONE_NAMES = ["below_zone_1", "zone_1_warm_up", "zone_2_fat_burn",
              "zone_3_aerobic", "zone_4_anaerobic", "zone_5_maximum"]


def zone_minutes(workouts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Minutes in each heart-rate zone, summed over workouts.

    Zones are summed by position. The watch's boundaries are the ones from
    the latest workout; when they changed inside the range the result says
    so, since a zone then covers slightly different heart rates.
    """
    totals: list[float] = []
    bounds: list[tuple[int, int]] | None = None
    shapes: set[tuple[int, ...]] = set()
    counted = 0
    for w in sorted(workouts, key=lambda w: w.get("start_local") or ""):
        zones = (w.get("heart_rate_zones") or {}).get("zones")
        if not zones:
            continue
        counted += 1
        shapes.add(tuple(z["upper_bpm"] for z in zones))
        bounds = [(z["lower_bpm"], z["upper_bpm"]) for z in zones]
        for i, z in enumerate(zones):
            if i >= len(totals):
                totals.append(0.0)
            totals[i] += z["seconds"] / 60
    if not counted or bounds is None:
        return None
    named = len(totals) == len(ZONE_NAMES)
    out: dict[str, Any] = {"workouts_with_zones": counted, "zones": []}
    total = sum(totals) or 1
    for i, minutes in enumerate(totals):
        entry = {"zone": ZONE_NAMES[i] if named else f"zone_index_{i}",
                 "minutes": round(minutes),
                 "percent": round(minutes / total * 100, 1)}
        if i < len(bounds):
            entry["bpm"] = f"{bounds[i][0]}-{bounds[i][1]}"
        out["zones"].append(entry)
        if named and 1 <= i <= 5:
            out[f"zone_{i}_minutes"] = round(minutes)
    if named:
        out["names_note"] = ("Zone names follow the watch's usual five bands "
                             "above 50% of max heart rate; the first entry is "
                             "time below zone 1.")
    if len(shapes) > 1:
        out["boundaries_changed"] = True
        out["note"] = ("The watch's zone boundaries changed within this range; "
                       "bpm ranges shown are the latest ones.")
    out["method"] = "derived: sum of each workout's time-in-zone from the watch"
    return out
