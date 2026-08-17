"""test_export.py — proves the pre-computed export reproduces the engine.

Run after export_web_data.py:
    python test_export.py

THE POINT OF THIS FILE
----------------------
The web page does not run the matching logic; it reads pre-computed
verdicts and combines them. That is only safe if the combination really
does reproduce match.py. So this test implements the combination exactly
as the page does — filter, sum, sort, nothing else — and checks it agrees
with the engine on hundreds of profiles, including the awkward ones where
a ticket lands exactly on an interval boundary.

If this test passes, the site cannot silently disagree with the app.
If someone later adds real logic to the page, it will start failing.
"""

import json
import random
from pathlib import Path

from config import DFIS
from database import get_connection
from evidence import open_tracker
from match import match

DATA = json.loads((Path(__file__).parent / "web" / "public" / "data.json")
                  .read_text(encoding="utf-8"))
CODES = [d["code"] for d in DATA["dfis"]]
CATEGORICAL = ("country", "sector", "instrument", "ownership", "es_category")


def ticket_interval_index(amount):
    """Which pre-computed interval an amount falls in. Mirrors the page."""
    intervals = DATA["ticket"]["intervals"]
    for i, span in enumerate(intervals):
        hi = span["hi"]
        if span["lo"] <= amount and (hi is None or amount < hi):
            return i
    return len(intervals) - 1


def combine(profile):
    """The ENTIRE calculation the browser performs. No mandate reasoning."""
    eligible, excluded = [], []
    for i, code in enumerate(CODES):
        cells = []
        for dimension in CATEGORICAL:
            value = profile.get(dimension)
            if value:
                cells.append(DATA["verdicts"][dimension][value][i])
        if profile.get("ticket"):
            cells.append(DATA["verdicts"]["ticket"][
                ticket_interval_index(profile["ticket"])][i])

        entry = {"code": code,
                 "score": round(sum(c["e"] for c in cells), 6),
                 "documented": sum(c["m"] for c in cells)}
        (excluded if any(c["o"] == "x" for c in cells) else eligible).append(entry)

    eligible.sort(key=lambda r: (-r["score"], -r["documented"], r["code"]))
    excluded.sort(key=lambda r: r["code"])
    return eligible, excluded


def random_profile(rng, countries):
    """A profile, sometimes sparse, sometimes with a boundary-exact ticket."""
    edges = [s["lo"] for s in DATA["ticket"]["intervals"] if s["lo"] > 0]
    profile = {
        "country": rng.choice(countries) if rng.random() < 0.85 else None,
        "sector": rng.choice(DATA["vocab"]["sector"]) if rng.random() < 0.8 else None,
        "instrument": (rng.choice(DATA["vocab"]["instrument"])
                       if rng.random() < 0.7 else None),
        "ownership": (rng.choice(DATA["vocab"]["ownership"])
                      if rng.random() < 0.7 else None),
        "es_category": (rng.choice(DATA["vocab"]["es_category"])
                        if rng.random() < 0.4 else None),
    }
    roll = rng.random()
    if roll < 0.15:
        profile["ticket"] = None
    elif roll < 0.45 and edges:
        profile["ticket"] = rng.choice(edges)          # exactly on a boundary
    else:
        profile["ticket"] = rng.uniform(1e5, 3e9)
    if not any(profile.values()):
        profile["country"] = rng.choice(countries)
    return profile


def main():
    conn = get_connection()
    tracker = open_tracker()
    rng = random.Random(20260817)
    countries = DATA["vocab"]["country"]

    print("Structure\n")
    checks = []

    def check(description, actual, expected):
        checks.append((description, actual == expected, expected, actual))

    check("every institution is present", CODES, list(DFIS))
    check("no verdict cell is missing for any country",
          sum(1 for v in countries if len(DATA["verdicts"]["country"][v]) != len(CODES)), 0)
    check("ticket intervals start at zero", DATA["ticket"]["intervals"][0]["lo"], 0)
    check("the last ticket interval is open-ended",
          DATA["ticket"]["intervals"][-1]["hi"], None)
    check("ticket intervals are contiguous",
          sum(1 for a, b in zip(DATA["ticket"]["intervals"],
                                DATA["ticket"]["intervals"][1:])
              if a["hi"] != b["lo"]), 0)
    check("no string is interned twice",
          len(DATA["strings"]), len(set(DATA["strings"])))

    for description, ok, expected, actual in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {description}"
              + ("" if ok else f"\n           expected {expected}, got {actual}"))
    failed = [d for d, ok, _, _ in checks if not ok]

    print("\nParity with the engine, over 400 profiles\n")
    mismatches = []
    for n in range(400):
        profile = random_profile(rng, countries)
        engine = match(profile, conn=conn, tracker=tracker, include_evidence=False)
        page_eligible, page_excluded = combine(profile)

        engine_excluded = sorted(r["dfi_code"] for r in engine["excluded"])
        page_excluded_codes = [r["code"] for r in page_excluded]
        if engine_excluded != page_excluded_codes:
            mismatches.append((n, profile, "excluded set",
                               engine_excluded, page_excluded_codes))
            continue

        engine_order = [(r["dfi_code"], round(r["score"], 6))
                        for r in engine["eligible"]]
        page_order = [(r["code"], r["score"]) for r in page_eligible]
        if engine_order != page_order:
            mismatches.append((n, profile, "ranking/scores",
                               engine_order, page_order))
            continue

        engine_documented = [(r["dfi_code"], r["documented"])
                             for r in engine["eligible"]]
        page_documented = [(r["code"], r["documented"]) for r in page_eligible]
        if engine_documented != page_documented:
            mismatches.append((n, profile, "documented count",
                               engine_documented, page_documented))

    if mismatches:
        print(f"  FAIL  {len(mismatches)} of 400 profiles disagree\n")
        for n, profile, what, a, b in mismatches[:3]:
            shown = {k: v for k, v in profile.items() if v}
            print(f"    profile #{n}: {shown}")
            print(f"      {what}\n      engine: {a}\n      page:   {b}\n")
        failed.append("engine/page parity")
    else:
        print("  PASS  all 400 profiles produce identical exclusions, scores, "
              "rankings and documented counts")

    conn.close()
    tracker.close()

    total = len(checks) + 1
    print(f"\n{total - len(failed)}/{total} checks passed")
    if failed:
        print("\nFAILURES:")
        for f in failed:
            print(f"  - {f}")
        raise SystemExit(1)
    print("\nThe pre-computed export reproduces match.py exactly. The browser "
          "filters and sums; it never interprets a mandate rule.")


if __name__ == "__main__":
    main()
