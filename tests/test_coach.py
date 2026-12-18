"""The coaching layer: exercise names and muscles, the daily table, period
comparisons, recovery, correlations, sleep regularity, plan targets and
heart-rate zone totals. Pure functions, no network."""

from __future__ import annotations

import datetime as dt

import pytest

from zepp_mcp import exercises, insights


@pytest.fixture(autouse=True)
def no_user_codes(monkeypatch):
    monkeypatch.delenv("ZEPP_EXERCISE_CODES", raising=False)


# -- exercises ---------------------------------------------------------------

@pytest.mark.parametrize("name, primary", [
    ("Biceps Curl", "biceps"),
    ("Lying Tricep Extensions", "triceps"),
    ("Romanian Deadlifts", "hamstrings"),
    ("Deadlift", "glutes"),
    ("Dumbbell Bench Press", "chest"),
    ("Push-ups", "chest"),
    ("Lat Pulldown", "back"),
    ("Seated Cable Row", "back"),
    ("Upright Row", "shoulders"),
    ("Leg Curl", "hamstrings"),
    ("Hammer Curls", "biceps"),
    ("Barbell Squats", "quads"),
    ("Walking Lunges", "quads"),
    ("Calf Raises", "calves"),
    ("Plank", "abs"),
    ("Russian Twist", "obliques"),
    ("Face Pulls", "rear_shoulders"),
    ("Overhead Press", "shoulders"),
    ("Dips", "triceps"),
])
def test_exercise_names_map_to_their_main_muscle(name, primary):
    found = exercises.muscles_for(name)
    assert found is not None and primary in found[0]


def test_an_unknown_exercise_has_no_muscles():
    assert exercises.muscles_for("Zumba") is None


def test_the_codes_read_from_the_app_are_named():
    assert exercises.label(65) == "biceps curl"
    assert exercises.label(13) == "lying triceps extension"
    assert exercises.lookup(65).confidence == "observed"
    assert exercises.label(62) == "push-up" and exercises.label(64) == "pull-up"
    assert exercises.muscles_for(exercises.label(5))[0] == ("back",)
    assert exercises.label(0) is None
    assert exercises.label(4242) is None


def test_user_codes_add_names_and_can_override_muscles(monkeypatch):
    monkeypatch.setenv("ZEPP_EXERCISE_CODES",
                       '{"6": "bench press", "60": {"name": "Pec thing", '
                       '"primary": ["chest"], "secondary": ["shoulders", "nope"]}, '
                       '"x": "bad", "7": ""}')
    known, problems = exercises.table()
    assert known[6].primary == ("chest",) and known[6].confidence == "user"
    assert known[60].primary == ("chest",) and known[60].secondary == ("shoulders",)
    assert known[60].muscles_from == "ZEPP_EXERCISE_CODES"
    assert known[65].name == "biceps curl"
    assert len(problems) == 2


def test_user_codes_from_a_file(monkeypatch, tmp_path):
    path = tmp_path / "codes.json"
    path.write_text('{"14": "lat pulldown"}', encoding="utf-8")
    monkeypatch.setenv("ZEPP_EXERCISE_CODES", str(path))
    assert exercises.label(14) == "lat pulldown"


def test_broken_user_codes_are_reported_not_raised(monkeypatch):
    monkeypatch.setenv("ZEPP_EXERCISE_CODES", "{not json")
    known, problems = exercises.table()
    assert 65 in known and problems


def _strength(date: str, codes: list[int]) -> dict:
    sets = [{"reps": 8, "exercise_code": c} for c in codes]
    return {"start_local": f"{date}T19:00:00+05:30", "sport": "strength_training",
            "sport_family": "strength",
            "strength": {"sets": {"sets_recorded": len(sets), "sets": sets}}}


def test_muscle_breakdown_counts_primary_and_secondary_apart():
    out = exercises.muscle_breakdown([
        _strength("2026-12-15", [65, 65, 13, 0, 99]),
        _strength("2026-12-17", [65]),
    ])
    assert out["strength_sessions"] == 2 and out["total_sets"] == 6
    assert out["labelled_sets"] == 4
    assert out["unspecified_sets"] == 1 and out["unnamed_code_sets"] == 1
    assert out["by_muscle"]["biceps"] == {"primary_sets": 3, "secondary_sets": 0}
    assert out["by_muscle"]["forearms"]["secondary_sets"] == 3
    assert out["by_muscle"]["triceps"]["primary_sets"] == 1
    assert out["by_region"]["pull"]["primary_sets"] == 3
    assert "chest" in out["muscles_without_named_sets"]
    top = out["by_exercise"][0]
    assert top["code"] == 65 and top["sets"] == 3 and top["sessions"] == 2
    unnamed = next(e for e in out["by_exercise"] if e["code"] == 99)
    assert unnamed["name"] is None


def test_mostly_unlabelled_sets_say_the_counts_are_a_floor():
    out = exercises.muscle_breakdown([_strength("2026-12-15", [0, 0, 0, 65])])
    assert "lower bound" in out["note"]


# -- daily table, snapshot, compare -----------------------------------------

def _night(date: str, minutes: int, onset: str, wake: str, **extra) -> dict:
    return {"status": "ok", "date": date, "total_asleep_minutes": minutes,
            "start_local": onset, "end_local": wake, **extra}


def test_clock_and_minutes_from_midnight():
    assert insights._minutes_from_midnight("2026-12-14T23:20+05:30", "2026-12-15") == -40
    assert insights._minutes_from_midnight("2026-12-15T00:36+05:30", "2026-12-15") == 36
    assert insights.clock(-40) == "23:20" and insights.clock(36) == "00:36"
    assert insights.clock(None) is None


def test_daily_table_keeps_missing_values_absent():
    table = insights.daily_table(
        "2026-12-14", "2026-12-16",
        days=[{"date": "2026-12-14", "steps": 4000}, {"date": "2026-12-15", "steps": 0}],
        nights=[_night("2026-12-15", 380, "2026-12-14T23:53+05:30",
                       "2026-12-15T07:01+05:30", sleep_score=64),
                {"status": "no_data", "date": "2026-12-16"}],
        readiness=[{"date": "2026-12-15", "readiness_score": 78,
                    "sleep_hrv_rmssd_ms": 47}],
        workouts=[_strength("2026-12-15", [65, 65])])
    assert set(table) == {"2026-12-14", "2026-12-15", "2026-12-16"}
    assert table["2026-12-14"]["steps"] == 4000
    assert "steps" not in table["2026-12-15"]
    assert table["2026-12-15"]["bedtime_minutes"] == -7
    assert table["2026-12-15"]["hrv"] == 47
    assert table["2026-12-15"]["strength_sets"] == 2
    assert table["2026-12-15"]["workouts"] == ["strength"]
    assert "sleep_minutes" not in table["2026-12-16"]


def test_workout_kinds():
    assert insights.workout_kind({"sport_family": "strength"}) == "strength"
    assert insights.workout_kind({"sport": "auto_detected_activity",
                                  "sport_family": "other"}) == "auto_detected"
    assert insights.workout_kind({"sport_family": "swimming"}) == "cardio"
    assert insights.workout_kind({"sport_family": "mind_body"}) == "other"


def _week(start: str, sleep: int, stress: int, steps: int) -> dict:
    first = dt.date.fromisoformat(start)
    table = {}
    for i in range(7):
        day = (first + dt.timedelta(days=i)).isoformat()
        table[day] = {"date": day, "sleep_minutes": sleep, "stress": stress,
                      "steps": steps, "bedtime_minutes": 30}
    return table


def test_compare_names_better_worse_and_unchanged():
    table = {**_week("2026-12-05", 360, 30, 5000), **_week("2026-12-12", 400, 40, 5050)}
    now = insights.snapshot(table, "2026-12-12", "2026-12-18")
    before = insights.snapshot(table, "2026-12-05", "2026-12-11")
    out = insights.compare(now, before)
    assert out["changes"]["avg_sleep_minutes"]["verdict"] == "better"
    assert out["changes"]["avg_stress"]["verdict"] == "worse"
    assert out["changes"]["avg_daily_steps"]["verdict"] == "about_the_same"
    assert out["changes"]["avg_bedtime_minutes"]["verdict"] == "about_the_same"
    assert "avg_sleep_minutes" in out["better"] and "avg_stress" in out["worse"]
    assert now["avg_bedtime"] == "00:30"


def test_a_later_bedtime_is_worse():
    early = _week("2026-12-05", 400, 30, 5000)
    late = _week("2026-12-12", 400, 30, 5000)
    for row in late.values():
        row["bedtime_minutes"] = 75
    table = {**early, **late}
    out = insights.compare(insights.snapshot(table, "2026-12-12", "2026-12-18"),
                           insights.snapshot(table, "2026-12-05", "2026-12-11"))
    bed = out["changes"]["avg_bedtime_minutes"]
    assert bed["verdict"] == "worse" and bed["note"] == "45 minutes later"


# -- recovery -----------------------------------------------------------------

def _history(days: int = 20) -> list[dict]:
    rows = []
    for i in range(days):
        rows.append({"hrv": 52 + (i % 3) - 1, "resting_heart_rate": 57 + (i % 2),
                     "respiratory_rate": 15.5, "sleep_minutes": 390 + (i % 5) * 10,
                     "readiness": 80})
    return rows


def test_bad_signals_mean_take_it_easy():
    today = {"hrv": 38, "resting_heart_rate": 64, "respiratory_rate": 17,
             "sleep_minutes": 300, "readiness": 62}
    out = insights.recovery(today, _history(), acute_load=100,
                            chronic_weekly_load=100)
    assert out["verdict"] == "take_it_easy"
    statuses = {s["signal"]: s.get("status") for s in out["signals"]}
    assert statuses["overnight HRV"] == "worse_than_usual"
    assert statuses["resting heart rate"] == "worse_than_usual"


def test_good_signals_mean_go_hard():
    today = {"hrv": 60, "resting_heart_rate": 56, "respiratory_rate": 15.4,
             "sleep_minutes": 420, "readiness": 88}
    out = insights.recovery(today, _history(), acute_load=90,
                            chronic_weekly_load=100)
    assert out["verdict"] == "go_hard"
    assert out["training_load"]["status"] == "steady"


def test_one_short_night_alone_is_not_counted_twice():
    today = {"hrv": 52, "resting_heart_rate": 57, "respiratory_rate": 15.5,
             "sleep_minutes": 300, "readiness": 78}
    out = insights.recovery(today, _history(), acute_load=100,
                            chronic_weekly_load=100)
    assert out["verdict"] == "normal_session"


def test_a_load_spike_is_flagged():
    today = {"hrv": 52, "resting_heart_rate": 57, "readiness": 78}
    out = insights.recovery(today, _history(), acute_load=300,
                            chronic_weekly_load=100)
    assert out["training_load"]["status"] == "sharp_increase"


def test_recovery_without_enough_history_says_so():
    out = insights.recovery({"hrv": 50}, _history(3), 0, None)
    hrv = next(s for s in out["signals"] if s["signal"] == "overnight HRV")
    assert hrv["status"] == "no_baseline"
    assert "ratio" not in out["training_load"]


# -- correlation ----------------------------------------------------------------

def _series(n: int, x, y) -> dict:
    first = dt.date(2026, 11, 1)
    return {(first + dt.timedelta(days=i)).isoformat():
            {"date": (first + dt.timedelta(days=i)).isoformat(),
             "sleep_minutes": x(i), "stress": y(i)} for i in range(n)}


def test_shorter_sleep_with_higher_stress_reads_as_opposite_ways():
    table = _series(30, lambda i: 300 + i * 5, lambda i: 60 - i)
    out = insights.correlate(table, "sleep_minutes", "stress")
    assert out["status"] == "ok" and out["strength"] == "strong"
    assert out["direction"] == "opposite_ways" and out["spearman_r"] == -1.0
    assert out["when_x_was_lowest_third"]["avg_y"] > out["when_x_was_highest_third"]["avg_y"]


def test_a_lag_pairs_x_with_a_later_y():
    table = _series(20, lambda i: i, lambda i: (i - 1) * 2)
    assert insights.correlate(table, "sleep_minutes", "stress", 1)["spearman_r"] == 1.0
    assert insights.correlate(table, "sleep_minutes", "stress", 1)["pairs"] == 19


def test_too_few_days_is_not_a_correlation():
    out = insights.correlate(_series(5, lambda i: i, lambda i: i), "sleep_minutes", "stress")
    assert out["status"] == "too_few_days" and "spearman_r" not in out


def test_constant_values_have_no_correlation():
    out = insights.correlate(_series(12, lambda i: 400, lambda i: i), "sleep_minutes", "stress")
    assert out["status"] == "no_variation"


def test_tied_ranks_average():
    assert insights._ranks([3, 1, 3, 2]) == [3.5, 1, 3.5, 2]


# -- regularity -------------------------------------------------------------------

def test_regularity_measures_debt_and_weekend_shift():
    first = dt.date(2026, 11, 30)  # a Monday
    table = {}
    for i in range(14):
        day = first + dt.timedelta(days=i)
        weekend = day.weekday() >= 5
        table[day.isoformat()] = {
            "date": day.isoformat(), "sleep_minutes": 480 if weekend else 360,
            "bedtime_minutes": 60 if weekend else -30,
            "wake_minutes": 600 if weekend else 390}
    out = insights.regularity(table, 420, -30)
    assert out["nights"] == 14
    assert out["nights_meeting_target"] == 4
    assert out["sleep_debt_minutes"] == 10 * 60
    assert out["nights_asleep_before_midnight"] == 10
    assert out["nights_asleep_by_goal"] == 10
    jet = out["weekday_vs_weekend"]
    assert jet["social_jetlag_minutes"] == round(abs((60 + 600) / 2 - (-30 + 390) / 2))
    assert out["sleep_onset"]["average"] is not None


def test_regularity_needs_three_nights():
    out = insights.regularity({"2026-12-01": {"date": "2026-12-01", "sleep_minutes": 400}},
                              420, None)
    assert out["status"] == "too_few_nights"


# -- plan --------------------------------------------------------------------------

def test_plan_progress_counts_targets_and_what_is_left():
    table = {}
    first = dt.date(2026, 12, 14)
    for i in range(7):
        day = (first + dt.timedelta(days=i)).isoformat()
        table[day] = {"date": day}
    for day, steps, sleep, onset in (("2026-12-14", 8000, 430, -20),
                                     ("2026-12-15", 6000, 380, 50),
                                     ("2026-12-16", 9000, 440, 10)):
        table[day].update(steps=steps, sleep_minutes=sleep, bedtime_minutes=onset,
                          pai=60)
    table["2026-12-17"]["steps"] = 1200  # today, still counting
    found = [_strength("2026-12-14", [65]), _strength("2026-12-16", [13]),
             {"start_local": "2026-12-15T07:00+05:30", "sport": "outdoor_running",
              "sport_family": "running", "summary": {"moving_time_seconds": 1800}}]
    targets = {"daily_steps": 7000, "strength_sessions": 3, "cardio_sessions": 2,
               "cardio_minutes": 60, "zone2_minutes": 0, "pai": 100,
               "sleep_hours": 7, "bedtime_minutes": 0}
    out = insights.plan_progress(table, "2026-12-14", "2026-12-20", "2026-12-17",
                                 targets, found, None)
    by = {t["target"]: t for t in out["targets"]}
    assert by["daily_steps"]["days_met"] == 2 and by["daily_steps"]["days_counted"] == 3
    assert by["daily_steps"]["today_so_far"] == 1200
    assert by["strength_sessions"]["actual"] == 2 and by["strength_sessions"]["remaining"] == 1
    assert by["cardio_sessions"]["actual"] == 1
    assert by["cardio_minutes"]["actual"] == 30
    assert by["pai"]["met"] is False
    assert by["sleep_hours"]["nights_met"] == 2
    assert by["bedtime"]["goal"] == "00:00" and by["bedtime"]["nights_met"] == 1
    assert "zone2_minutes" not in by
    assert out["days_left"] == 4


# -- zones --------------------------------------------------------------------------

def _zoned(start: str, seconds: list[int], uppers=(99, 118, 138, 158, 178, 198)) -> dict:
    lower = [0, *uppers[:-1]]
    return {"start_local": start, "heart_rate_zones": {"zones": [
        {"lower_bpm": lo, "upper_bpm": up, "seconds": s}
        for lo, up, s in zip(lower, uppers, seconds)]}}


def test_zone_minutes_sum_across_workouts():
    out = insights.zone_minutes([
        _zoned("2026-12-15T19:00", [600, 1200, 600, 0, 0, 0]),
        _zoned("2026-12-16T19:00", [0, 600, 1800, 60, 0, 0]),
        {"start_local": "2026-12-17T19:00"},
    ])
    assert out["workouts_with_zones"] == 2
    assert out["zone_1_minutes"] == 30 and out["zone_2_minutes"] == 40
    assert out["zones"][2]["bpm"] == "118-138"
    assert "boundaries_changed" not in out


def test_changed_zone_boundaries_are_flagged():
    out = insights.zone_minutes([
        _zoned("2026-12-15T19:00", [60] * 6),
        _zoned("2026-12-16T19:00", [60] * 6, (100, 120, 140, 160, 180, 200)),
    ])
    assert out["boundaries_changed"] is True
    assert out["zones"][1]["bpm"] == "100-120"


def test_no_zones_is_none():
    assert insights.zone_minutes([{"start_local": "x"}]) is None
