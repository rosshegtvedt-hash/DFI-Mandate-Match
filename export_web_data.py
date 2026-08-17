"""export_web_data.py — writes the JSON the Next.js site reads
(web/public/data.json).

Run after the pipeline, before deploying:
    python export_web_data.py

WHY THIS FILE EXISTS IN THIS SHAPE
----------------------------------
The matching logic lives in Python and must stay there. Porting it to
JavaScript would create a second implementation that drifts from the
first, and the whole point of this project is that every verdict traces
to one rulebook.

So the browser is given ANSWERS, not rules to interpret. The trick that
makes that possible is that the engine judges each dimension
independently: a DFI's country verdict does not depend on the sector, and
its score is the sum of per-dimension contributions. So instead of
exporting every combination of profile (astronomically many), we export
one cell per (institution, dimension, value) — about 1,800 cells — and
the page does nothing cleverer than:

    pick the cells matching the profile
      -> if any says "exclude", the institution is out
      -> otherwise add up the points and sort

No mandate reasoning happens in the browser. Every reason string,
citation, exclusion and score in the export was produced by match.py's
own functions, imported below rather than reimplemented.

TICKET SIZE is the one continuous dimension, so it is exported as
intervals. The boundaries are derived from the stored rules themselves
(each ticket rule's min and max, plus the stretch multiples), which means
behaviour is genuinely constant inside every interval — the intervals are
exact, not an approximation.
"""

import json
import math
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config import (DB_PATH, DFIS, ES_CATEGORIES, EVIDENCE_CAVEATS,
                    EVIDENCE_ROW_FILTERS, EVIDENCE_SINCE_YEAR, INSTRUMENTS,
                    OWNERSHIP_TYPES, SECTORS, TRACKER_DB_PATH, valid_countries)
from database import get_connection
from evidence import _row_filter, _tracker_name, open_tracker, ticket_stats
from match import (TICKET_STRETCH_FACTOR, _hard_verdict, _soft_points,
                   load_coverage, load_rules)

OUT_PATH = Path(__file__).parent / "web" / "public" / "data.json"

# Deal counts below this are not exported per country/sector, to keep the
# payload small. The site shows "—" rather than inventing a zero.
MIN_EVIDENCE_CELL = 1


class Strings:
    """Intern repeated text once and refer to it by index.

    Citations repeat enormously — all 95 BII country cells share one — so
    this is the difference between a 6 MB file and a 1 MB one.
    """

    def __init__(self):
        self.values = []
        self._index = {}

    def add(self, text):
        if text is None or text == "":
            return None
        key = str(text)
        if key not in self._index:
            self._index[key] = len(self.values)
            self.values.append(key)
        return self._index[key]


OUTCOME_CODE = {"pass": "p", "exclude": "x", "unknown": "u"}


def cell_for(rules, coverage, dimension, value, strings):
    """One (institution, dimension, value) verdict, straight from the engine."""
    outcome, detail = _hard_verdict(rules, coverage, dimension, value)
    earned, _available, explanations = _soft_points(rules, dimension, value)

    # Mirror match.py's rewording of an "unknown" that soft rules speak to.
    if explanations and outcome == "unknown":
        if detail.get("kind") != "rule_not_materialised":
            if any(e["provenance"] == "published" for e in explanations):
                detail["reason"] = ("no published rule decides eligibility here; "
                                    "the institution states a preference (below)")
            else:
                detail["reason"] = ("no published rule on this point — ranked on "
                                    "observed deals only")

    cell = {"o": OUTCOME_CODE[outcome],
            "r": strings.add(detail.get("reason")),
            "c": strings.add(detail.get("citation")),
            "u": strings.add(detail.get("source_url")),
            "n": strings.add(detail.get("notes")),
            "e": round(earned, 4)}
    if explanations:
        cell["s"] = [{"p": round(x["points"], 4),
                      "d": 1 if x["provenance"] == "derived" else 0,
                      "t": strings.add(x["text"]),
                      "c": strings.add(x["citation"]),
                      "k": 1 if x.get("counted", True) else 0}
                     for x in explanations]
    # documented-ness, computed the same way match.py does
    cell["m"] = 1 if (outcome == "pass" or (explanations and outcome == "unknown")) else 0
    return cell


def ticket_intervals(conn):
    """Boundaries where any institution's ticket behaviour changes.

    Each edge is the FIRST amount of a new behaviour region, and the
    intervals are then half-open [lo, hi).

    Getting this right is fiddly because the two kinds of bound are not
    symmetric, and treating them alike silently mis-scores every deal that
    lands exactly on a boundary:

        a minimum is inclusive  (value < min  is out, so min itself is IN)
            -> a new region begins AT the minimum
        a maximum is inclusive  (value > max  is out, so max itself is IN)
            -> a new region begins JUST ABOVE the maximum

    math.nextafter gives that "just above" exactly, so no real amount can
    fall between two intervals. The lower edge of an interval is always a
    genuine member of it, which is why it is used as the probe.
    """
    edges = {0.0}
    for row in conn.execute("SELECT value_min, value_max FROM mandate_rules "
                            "WHERE dimension = 'ticket'"):
        if row["value_min"]:
            low = float(row["value_min"])
            edges.add(low)                                   # inclusive lower
            edges.add(low / TICKET_STRETCH_FACTOR)           # stretch, inclusive
        if row["value_max"]:
            high = float(row["value_max"])
            edges.add(math.nextafter(high, math.inf))        # just past the max
            edges.add(math.nextafter(high * TICKET_STRETCH_FACTOR, math.inf))
    ordered = sorted(edges)
    return [{"lo": low,
             "hi": ordered[i + 1] if i + 1 < len(ordered) else None,
             "probe": low}
            for i, low in enumerate(ordered)]


def main():
    conn = get_connection()
    tracker = open_tracker()

    rules = load_rules(conn)
    coverage = load_coverage(conn)
    strings = Strings()
    codes = list(DFIS)

    # ---- verdict cells, per dimension --------------------------------
    vocab = {"country": sorted(valid_countries()), "sector": list(SECTORS),
             "instrument": list(INSTRUMENTS), "ownership": list(OWNERSHIP_TYPES),
             "es_category": list(ES_CATEGORIES)}
    verdicts = {}
    for dimension, values in vocab.items():
        verdicts[dimension] = {
            value: [cell_for(rules.get((code, dimension), []),
                             coverage.get((code, dimension)),
                             dimension, value, strings)
                    for code in codes]
            for value in values}

    intervals = ticket_intervals(conn)
    verdicts["ticket"] = [
        [cell_for(rules.get((code, "ticket"), []), coverage.get((code, "ticket")),
                  "ticket", interval["probe"], strings)
         for code in codes]
        for interval in intervals]

    # ---- evidence -----------------------------------------------------
    year = ("COALESCE(CAST(strftime('%Y', approval_date) AS INTEGER), fiscal_year)")
    overall, by_country, by_country_sector = {}, {}, {}
    for code in codes:
        institution = _tracker_name(code)
        if institution is None:
            overall[code] = None
            continue
        stats = ticket_stats(tracker, code)
        row = tracker.execute(
            f"SELECT COUNT(*) n, MAX({year}) latest FROM projects "
            f"WHERE institution = ? AND {year} >= ?{_row_filter(code)}",
            (institution, EVIDENCE_SINCE_YEAR)).fetchone()
        overall[code] = {"deals": row["n"], "latest": row["latest"],
                         "median": stats["median"], "p10": stats["p10"],
                         "p90": stats["p90"]}
        for r in tracker.execute(
            f"SELECT canonical_country c, COUNT(*) n FROM projects "
            f"WHERE institution = ? AND {year} >= ?{_row_filter(code)} "
            f"GROUP BY 1 HAVING n >= ?",
                (institution, EVIDENCE_SINCE_YEAR, MIN_EVIDENCE_CELL)):
            by_country.setdefault(r["c"], {})[code] = r["n"]
        for r in tracker.execute(
            f"SELECT canonical_country c, canonical_sector s, COUNT(*) n "
            f"FROM projects WHERE institution = ? AND {year} >= ?{_row_filter(code)} "
            f"AND canonical_sector IS NOT NULL GROUP BY 1, 2 HAVING n >= ?",
                (institution, EVIDENCE_SINCE_YEAR, MIN_EVIDENCE_CELL)):
            by_country_sector.setdefault(f"{r['c']}|{r['s']}", {})[code] = r["n"]

    tracker_as_of, tracker_deals = tracker.execute(
        "SELECT MAX(scraped_at), COUNT(*) FROM projects").fetchone()

    # ---- the rulebook, for the transparency tab ------------------------
    rulebook = [dict(r) for r in conn.execute(
        "SELECT dfi_code, dimension, rule_class, disposition, value, value_min, "
        "value_max, weight, provenance, source_title, source_url, as_of, notes "
        "FROM mandate_rules ORDER BY dfi_code, dimension, rule_class, value")]

    coverage_rows = [dict(r) for r in conn.execute(
        "SELECT dfi_code, dimension, coverage, source_url, as_of, notes "
        "FROM dimension_coverage ORDER BY dfi_code, dimension")]

    payload = {
        "generated": tracker_as_of[:10] if tracker_as_of else "",
        "tracker": {"as_of": (tracker_as_of or "")[:10], "deals": tracker_deals,
                    "since": EVIDENCE_SINCE_YEAR},
        "dfis": [{"code": c, "name": DFIS[c]["name"], "type": DFIS[c]["type"],
                  "caveat": EVIDENCE_CAVEATS.get(c),
                  "filter": EVIDENCE_ROW_FILTERS.get(c)} for c in codes],
        "vocab": vocab,
        "ticket": {"intervals": [{"lo": i["lo"], "hi": i["hi"]} for i in intervals]},
        "verdicts": verdicts,
        "evidence": {"overall": overall, "by_country": by_country,
                     "by_country_sector": by_country_sector},
        "coverage": coverage_rows,
        "rules": rulebook,
        "strings": strings.values,
    }

    conn.close()
    tracker.close()

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False,
                                   separators=(",", ":")), encoding="utf-8")
    cells = sum(len(v) for v in verdicts.values() if isinstance(v, dict)) * len(codes)
    cells += len(intervals) * len(codes)
    print(f"Wrote {OUT_PATH}")
    print(f"  {cells:,} verdict cells, {len(intervals)} ticket intervals, "
          f"{len(strings.values):,} interned strings")
    print(f"  {len(rulebook):,} rules, {len(coverage_rows)} coverage rows")
    print(f"  {OUT_PATH.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
