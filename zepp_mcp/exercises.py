"""Strength exercise codes, their names, and the muscles they train.

The watch stores each strength set as a rep count and a numeric exercise
code (`actionType` in `strength_training_group`). Zepp's cloud never sends
the name: the Zepp app holds the name table itself, so a set shows as
"Biceps Curl" in the app and as `65` here.

Names come from two places, and each result says which:

  observed  Matched set for set against the Zepp app's own Set Details
            screen for a real session on this project's account.
  user      Supplied through ZEPP_EXERCISE_CODES (below).

Code 0 is a set the watch logged without an exercise -- the app shows
"Choose a workout" for it. Its muscles are unknown and stay that way.

ZEPP_EXERCISE_CODES is a JSON object, or the path of a JSON file holding
one. A value is a name, or an object with a name and, optionally, the
muscles when the built-in guess is wrong or missing:

    ZEPP_EXERCISE_CODES='{"6": "bench press",
                          "60": {"name": "cable fly", "primary": ["chest"]}}'

Muscles come from the exercise NAME, matched against the patterns below.
They are general anatomy, not a measurement: the watch does not know which
muscles worked. Primary muscles move the load; secondary ones assist.
"""

from __future__ import annotations

import functools
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MUSCLES: dict[str, str] = {
    "chest": "push",
    "shoulders": "push",
    "triceps": "push",
    "back": "pull",
    "biceps": "pull",
    "rear_shoulders": "pull",
    "traps": "pull",
    "forearms": "pull",
    "quads": "legs",
    "hamstrings": "legs",
    "glutes": "legs",
    "calves": "legs",
    "adductors": "legs",
    "lower_back": "core",
    "abs": "core",
    "obliques": "core",
}

# Ordered: the first pattern that matches the normalised name wins, so the
# specific ("romanian deadlift") come before the general ("deadlift").
_PATTERNS: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    (r"romanian deadlift|rdl|stiff leg|good morning",
     ("hamstrings", "glutes"), ("lower_back",)),
    (r"deadlift", ("glutes", "hamstrings", "back"), ("quads", "lower_back", "traps", "forearms")),
    (r"hip thrust|glute bridge|bridge", ("glutes",), ("hamstrings",)),
    (r"bulgarian|split squat|lunge|step up", ("quads", "glutes"), ("hamstrings", "adductors")),
    (r"squat|leg press|hack", ("quads", "glutes"), ("adductors", "hamstrings", "lower_back")),
    (r"leg extension", ("quads",), ()),
    (r"leg curl|hamstring curl|nordic", ("hamstrings",), ("calves",)),
    (r"calf|calves", ("calves",), ()),
    (r"adduct", ("adductors",), ()),
    (r"abduct", ("glutes",), ()),
    (r"kettlebell swing|swing", ("glutes", "hamstrings"), ("lower_back", "shoulders")),
    (r"back extension|hyperextension|superman", ("lower_back",), ("glutes", "hamstrings")),
    (r"hammer curl|reverse curl", ("biceps", "forearms"), ()),
    (r"wrist curl|forearm|farmer", ("forearms",), ("traps",)),
    (r"curl", ("biceps",), ("forearms",)),
    (r"tricep|skull|kickback|pushdown|push down|french press|close grip bench",
     ("triceps",), ()),
    (r"dip", ("triceps", "chest"), ("shoulders",)),
    (r"face pull|rear delt|reverse fly|reverse flye", ("rear_shoulders",), ("traps", "back")),
    (r"lateral raise|side raise|upright row", ("shoulders",), ("traps",)),
    (r"front raise", ("shoulders",), ()),
    (r"overhead press|shoulder press|military|arnold|push press|pike",
     ("shoulders",), ("triceps",)),
    (r"shrug", ("traps",), ("forearms",)),
    (r"pull up|pullup|chin up|chinup|pulldown|pull down|pullover",
     ("back",), ("biceps", "rear_shoulders")),
    (r"row", ("back",), ("biceps", "rear_shoulders", "traps")),
    (r"fly|flye|crossover|pec deck|chest press",
     ("chest",), ("shoulders",)),
    (r"bench|push up|pushup|press up", ("chest",), ("triceps", "shoulders")),
    (r"russian twist|woodchop|side plank|oblique", ("obliques",), ("abs",)),
    (r"crunch|sit up|situp|leg raise|knee raise|plank|ab wheel|rollout|hollow|dead bug|v up",
     ("abs",), ("obliques",)),
    (r"mountain climber|burpee|jumping jack|thruster|clean|snatch",
     ("quads", "glutes", "shoulders"), ("abs", "chest")),
]

def normalise(name: str) -> str:
    text = re.sub(r"[^a-z ]+", " ", name.lower().replace("-", " "))
    words = []
    for word in text.split():
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss") \
                and word not in ("biceps", "triceps", "calves"):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def muscles_for(name: str) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """Primary and secondary muscles for an exercise name, or None."""
    text = normalise(name)
    for pattern, primary, secondary in _PATTERNS:
        if re.search(rf"\b(?:{pattern})", text):
            return primary, secondary
    return None


@dataclass(frozen=True)
class Exercise:
    code: int
    name: str
    confidence: str
    primary: tuple[str, ...] = ()
    secondary: tuple[str, ...] = ()
    source: str = ""
    muscles_from: str = "name"

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "name": self.name,
                               "confidence": self.confidence}
        if self.primary:
            out["primary_muscles"] = list(self.primary)
            out["secondary_muscles"] = list(self.secondary)
            out["muscles_from"] = self.muscles_from
        else:
            out["muscles"] = "unknown"
        if self.source:
            out["source"] = self.source
        return out


UNSPECIFIED = 0

def _seen(sessions: int) -> str:
    return (f"Zepp app Set Details for {sessions} real strength "
            f"session{'s' if sessions > 1 else ''}, matched set for set on rep count")


# Each name was read off the Zepp app's Set Details screen and matched to
# the watch's codes for the same session, in order, on rep count. Every
# set in those sessions matched.
BUILT_IN: dict[int, tuple[str, str]] = {
    2: ("straight arm front squat", _seen(1)),
    4: ("triceps pushdown", _seen(1)),
    5: ("bent over row", _seen(3)),
    6: ("bench press", _seen(1)),
    13: ("lying triceps extension", _seen(1)),
    14: ("lateral raise", _seen(3)),
    62: ("push-up", _seen(2)),
    63: ("shoulder press", _seen(1)),
    64: ("pull-up", _seen(1)),
    65: ("biceps curl", _seen(4)),
}


def _from_name(code: int, name: str, confidence: str, source: str,
               primary: object = None, secondary: object = None) -> Exercise:
    if isinstance(primary, list) and all(m in MUSCLES for m in primary) and primary:
        second = tuple(m for m in (secondary or []) if m in MUSCLES) \
            if isinstance(secondary, list) else ()
        return Exercise(code, name, confidence, tuple(primary), second, source,
                        "ZEPP_EXERCISE_CODES")
    found = muscles_for(name)
    if found:
        return Exercise(code, name, confidence, found[0], found[1], source)
    return Exercise(code, name, confidence, source=source)


def _overrides() -> tuple[dict[int, Exercise], list[str]]:
    return _parse(os.environ.get("ZEPP_EXERCISE_CODES", "").strip())


@functools.lru_cache(maxsize=4)
def _parse(raw: str) -> tuple[dict[int, Exercise], list[str]]:
    """Cached on the setting's text, so each set looked up does not re-read
    a file. A changed file is picked up when the server restarts."""
    if not raw:
        return {}, []
    problems: list[str] = []
    text = raw
    if not raw.startswith("{"):
        try:
            text = Path(raw).expanduser().read_text(encoding="utf-8")
        except OSError:
            return {}, [f"ZEPP_EXERCISE_CODES names a file that cannot be read: {raw}"]
    try:
        blob = json.loads(text)
    except ValueError:
        return {}, ["ZEPP_EXERCISE_CODES is not valid JSON; it was ignored."]
    if not isinstance(blob, dict):
        return {}, ["ZEPP_EXERCISE_CODES must be a JSON object; it was ignored."]
    parsed: dict[int, Exercise] = {}
    for key, value in blob.items():
        try:
            code = int(key)
        except (TypeError, ValueError):
            problems.append(f"ignored {key!r}: codes are numbers")
            continue
        if isinstance(value, str) and value.strip():
            parsed[code] = _from_name(code, value.strip(), "user", "ZEPP_EXERCISE_CODES")
        elif isinstance(value, dict) and str(value.get("name", "")).strip():
            parsed[code] = _from_name(code, str(value["name"]).strip(), "user",
                                      "ZEPP_EXERCISE_CODES", value.get("primary"),
                                      value.get("secondary"))
        else:
            problems.append(f"ignored code {key}: give a name")
    return parsed, problems


def table() -> tuple[dict[int, Exercise], list[str]]:
    """Every named code, the user's entries winning over the built-in ones."""
    known = {code: _from_name(code, name, "observed", source)
             for code, (name, source) in BUILT_IN.items()}
    user, problems = _overrides()
    known.update(user)
    return known, problems


def lookup(code: object) -> Exercise | None:
    try:
        number = int(code)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return table()[0].get(number)


def label(code: object) -> str | None:
    found = lookup(code)
    return found.name if found else None


def muscle_breakdown(workouts: list[dict[str, Any]]) -> dict[str, Any]:
    """Sets per muscle group across strength workouts.

    A primary muscle gets the whole set; a secondary one half, kept apart
    so the two are never silently added together. Unnamed codes and code 0
    are counted as unlabelled sets, never spread over muscles.
    """
    known, problems = table()
    muscles: dict[str, dict[str, float]] = {}
    by_code: dict[int, dict[str, Any]] = {}
    unlabelled_sets = unspecified_sets = total_sets = sessions = 0
    for workout in workouts:
        sets = ((workout.get("strength") or {}).get("sets") or {}).get("sets")
        if not sets:
            continue
        sessions += 1
        for item in sets:
            code = item.get("exercise_code")
            if code is None:
                continue
            total_sets += 1
            entry = by_code.setdefault(code, {"code": code, "sets": 0, "reps": 0,
                                              "sessions": set()})
            entry["sets"] += 1
            entry["reps"] += item.get("reps") or 0
            entry["sessions"].add((workout.get("start_local") or "")[:10])
            exercise = known.get(code)
            if code == UNSPECIFIED:
                unspecified_sets += 1
                continue
            if exercise is None or not exercise.primary:
                unlabelled_sets += 1
                continue
            for muscle in exercise.primary:
                muscles.setdefault(muscle, {"primary_sets": 0, "secondary_sets": 0})
                muscles[muscle]["primary_sets"] += 1
            for muscle in exercise.secondary:
                muscles.setdefault(muscle, {"primary_sets": 0, "secondary_sets": 0})
                muscles[muscle]["secondary_sets"] += 1

    exercises = []
    for code, entry in sorted(by_code.items(), key=lambda kv: -kv[1]["sets"]):
        exercise = known.get(code)
        row = {"code": code, "sets": entry["sets"], "reps": entry["reps"],
               "sessions": len(entry["sessions"])}
        if code == UNSPECIFIED:
            row["name"] = "unspecified (no exercise chosen on the watch)"
        elif exercise:
            row.update({k: v for k, v in exercise.as_dict().items() if k != "code"})
        else:
            row["name"] = None
            row["note"] = "unnamed code: add it to ZEPP_EXERCISE_CODES"
        exercises.append(row)

    groups: dict[str, dict[str, float]] = {}
    for muscle, counts in muscles.items():
        region = groups.setdefault(MUSCLES[muscle], {"primary_sets": 0, "secondary_sets": 0})
        region["primary_sets"] += counts["primary_sets"]
        region["secondary_sets"] += counts["secondary_sets"]
    labelled = total_sets - unlabelled_sets - unspecified_sets
    out: dict[str, Any] = {
        "strength_sessions": sessions,
        "total_sets": total_sets,
        "labelled_sets": labelled,
        "unnamed_code_sets": unlabelled_sets,
        "unspecified_sets": unspecified_sets,
        "labelled_percent": round(labelled / total_sets * 100, 1) if total_sets else None,
        "by_muscle": dict(sorted(muscles.items(),
                                 key=lambda kv: -kv[1]["primary_sets"])),
        "by_region": groups,
        # Not "untrained": an unnamed set may well have worked them.
        "muscles_without_named_sets": sorted(m for m in MUSCLES if m not in muscles),
        "by_exercise": exercises,
        "method": "derived: muscles come from each exercise's name, not from "
                  "the watch; a primary muscle counts the whole set, a "
                  "secondary one is listed separately",
    }
    if problems:
        out["config_problems"] = problems
    if total_sets and labelled / total_sets < 0.8:
        out["note"] = (f"Only {labelled} of {total_sets} sets have a named exercise, "
                       "so muscle counts are a lower bound. Name more codes in "
                       "ZEPP_EXERCISE_CODES, and pick the exercise on the watch "
                       "so fewer sets are logged as unspecified.")
    return out


def describe() -> dict[str, Any]:
    known, problems = table()
    out: dict[str, Any] = {
        "named_codes": [e.as_dict() for e in sorted(known.values(), key=lambda e: e.code)],
        "unspecified_code": UNSPECIFIED,
        "muscle_groups": MUSCLES,
        "how_to_name_codes": "Set ZEPP_EXERCISE_CODES to a JSON object such as "
                             '{"6": "bench press"}. Match codes to names by comparing '
                             "a session's Set Details in the Zepp app with its sets "
                             "from zepp_list_workouts, in order.",
    }
    if problems:
        out["config_problems"] = problems
    return out
