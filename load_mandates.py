"""load_mandates.py — loads the two curated CSVs into the database.

    mandate_rules.csv      -> mandate_rules table
    dimension_coverage.csv -> dimension_coverage table

Run from the project folder:
    python load_mandates.py

The CSVs are the source of truth. Each run wipes and reloads both tables,
so editing a CSV in Excel and re-running is always safe and repeatable.

VALIDATION PHILOSOPHY
---------------------
A row that fails any check is logged to `quality_issues` and NOT loaded.
The loader never guesses what you meant. A misspelled country is a
rejected row you can see and fix, never a rule that silently matches
nothing.

Every value is checked against the controlled vocabularies in config.py.
Country names are checked against the tracker's canonical spellings plus
config.EXTRA_COUNTRIES — exact match only, never fuzzy. `Dominica` and
`Dominican Republic` are different countries and BII's policy lists both.
"""

import csv
from datetime import datetime

from config import (DFIS, DIMENSIONS, ES_CATEGORIES, INSTRUMENTS, MANDATE_CSV,
                    OWNERSHIP_TYPES, PROJECT_ROOT, SECTORS, valid_countries)
from database import get_connection, log_quality_issue, seed_dfis, utc_now

COVERAGE_CSV = PROJECT_ROOT / "dimension_coverage.csv"

# Which vocabulary each categorical dimension is checked against. 'ticket'
# is absent because it is numeric — it is handled separately.
VOCABULARIES = {
    "sector": set(SECTORS),
    "instrument": set(INSTRUMENTS),
    "ownership": set(OWNERSHIP_TYPES),
    "es_category": set(ES_CATEGORIES),
}

COVERAGE_VALUES = ("closed_list", "open_list", "rule_not_materialised",
                   "not_documented")


def _parse_date(text):
    """Parse a date and return it as YYYY-MM-DD, or None if unparseable.

    Accepts ISO (2026-04-01) and US-style M/D/YYYY (4/1/2026), because
    Excel silently rewrites dates into the latter when it saves a CSV.
    Refusing that format would make these files impossible to maintain in
    Excel. Whatever goes in, the database always receives ISO.
    """
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _optional_float(text):
    """'' -> None; otherwise a number. Raises ValueError on garbage."""
    text = (text or "").strip()
    return float(text) if text else None


def _validate_rule(row, countries):
    """Return (cleaned_values, error_message). Exactly one will be truthy."""
    dfi = (row.get("dfi_code") or "").strip()
    if dfi not in DFIS:
        return None, f"unknown DFI code {dfi!r} (not in config.DFIS)"

    dimension = (row.get("dimension") or "").strip()
    if dimension not in DIMENSIONS:
        return None, f"unknown dimension {dimension!r}"

    rule_class = (row.get("rule_class") or "").strip()
    disposition = (row.get("disposition") or "").strip()
    if rule_class == "hard" and disposition not in ("eligible", "excluded"):
        return None, (f"a hard rule must be 'eligible' or 'excluded', "
                      f"got {disposition!r} — hard rules gate, they do not rank")
    if rule_class == "soft" and disposition not in ("preferred", "deprioritized"):
        return None, (f"a soft rule must be 'preferred' or 'deprioritized', "
                      f"got {disposition!r} — soft rules rank, they do not gate")
    if rule_class not in ("hard", "soft"):
        return None, f"rule_class must be 'hard' or 'soft', got {rule_class!r}"

    value = (row.get("value") or "").strip() or None
    try:
        value_min = _optional_float(row.get("value_min"))
        value_max = _optional_float(row.get("value_max"))
        weight = _optional_float(row.get("weight"))
    except ValueError as exc:
        return None, f"non-numeric value_min/value_max/weight: {exc}"

    if dimension == "ticket":
        if value is not None:
            return None, "a ticket rule is a number range and must leave `value` empty"
        if value_min is None and value_max is None:
            return None, "a ticket rule needs value_min, value_max, or both"
    else:
        if value is None:
            return None, f"a {dimension} rule needs a value"
        if value_min is not None or value_max is not None:
            return None, f"a {dimension} rule is categorical and must not carry a number range"
        allowed = countries if dimension == "country" else VOCABULARIES[dimension]
        if value not in allowed:
            hint = ""
            # A near-miss on spelling is the single most likely mistake, and
            # the most dangerous, so name the closest legal value — without
            # ever silently substituting it.
            close = [a for a in allowed if a.lower() == value.lower()
                     or a.lower().startswith(value.lower()[:6])]
            if close:
                hint = f" — did you mean {sorted(close)[:3]}?"
            return None, f"{dimension} value {value!r} is not in the vocabulary{hint}"

    if rule_class == "soft" and (weight is None or weight <= 0):
        return None, "a soft rule needs a weight above 0, or it could never affect a ranking"
    if rule_class == "hard" and weight is not None:
        return None, "a hard rule must not carry a weight — a gate has no strength"

    provenance = (row.get("provenance") or "published").strip()
    if provenance not in ("published", "derived"):
        return None, f"provenance must be 'published' or 'derived', got {provenance!r}"
    if provenance == "derived" and rule_class == "hard":
        return None, ("a derived rule may never be a hard gate — what a DFI has not "
                      "done is not evidence that it cannot")

    source_url = (row.get("source_url") or "").strip()
    if not source_url:
        return None, "every mandate fact needs a source_url"

    as_of = _parse_date(row.get("as_of") or "")
    if not as_of:
        return None, (f"as_of {row.get('as_of')!r} is not a usable date "
                      f"(use YYYY-MM-DD; a bare year is not enough)")

    return (dfi, dimension, rule_class, disposition, value, value_min, value_max,
            weight, provenance, source_url,
            (row.get("source_title") or "").strip() or None,
            as_of, (row.get("notes") or "").strip() or None), None


def load_rules(conn, countries):
    """Wipe and reload mandate_rules from the CSV. Returns (loaded, rejected)."""
    conn.execute("DELETE FROM mandate_rules")
    loaded, rejected = 0, 0
    seen = {}

    with open(MANDATE_CSV, encoding="utf-8-sig", newline="") as f:
        for line_no, row in enumerate(csv.DictReader(f), start=2):
            if not any((v or "").strip() for v in row.values()):
                continue  # blank line

            values, error = _validate_rule(row, countries)
            if error:
                rejected += 1
                log_quality_issue(conn, (row.get("dfi_code") or "").strip() or None,
                                  "rejected_rule", f"line {line_no}: {error}", row)
                print(f"  REJECTED line {line_no}: {error}")
                continue

            # Catch duplicates in the CSV itself, with a line number the
            # database's own unique index could never give us.
            key = (values[0], values[1], values[2], values[4], values[5], values[6])
            if key in seen:
                rejected += 1
                log_quality_issue(conn, values[0], "duplicate_rule",
                                  f"line {line_no}: same fact already on line {seen[key]}", row)
                print(f"  REJECTED line {line_no}: duplicate of line {seen[key]}")
                continue
            seen[key] = line_no

            conn.execute(
                "INSERT INTO mandate_rules (dfi_code, dimension, rule_class, "
                "disposition, value, value_min, value_max, weight, provenance, "
                "source_url, source_title, as_of, notes, entered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values + (utc_now(),))
            loaded += 1

    return loaded, rejected


def load_coverage(conn):
    """Wipe and reload dimension_coverage. Returns (loaded, rejected)."""
    conn.execute("DELETE FROM dimension_coverage")
    loaded, rejected = 0, 0

    with open(COVERAGE_CSV, encoding="utf-8-sig", newline="") as f:
        for line_no, row in enumerate(csv.DictReader(f), start=2):
            dfi = (row.get("dfi_code") or "").strip()
            dimension = (row.get("dimension") or "").strip()
            coverage = (row.get("coverage") or "").strip()
            source_url = (row.get("source_url") or "").strip() or None
            as_of_raw = (row.get("as_of") or "").strip()
            as_of = _parse_date(as_of_raw) if as_of_raw else None

            error = None
            if dfi not in DFIS:
                error = f"unknown DFI code {dfi!r}"
            elif dimension not in DIMENSIONS:
                error = f"unknown dimension {dimension!r}"
            elif coverage not in COVERAGE_VALUES:
                error = f"coverage must be one of {COVERAGE_VALUES}, got {coverage!r}"
            elif coverage != "not_documented" and not (source_url and as_of):
                # A cited-but-unenumerable rule still has a citation, so
                # rule_not_materialised is held to the same standard as
                # closed_list and open_list — only "we have nothing" is exempt.
                error = ("claiming a list is closed or open is itself a mandate "
                         "fact, so it needs a source_url and a usable as_of date")

            if error:
                rejected += 1
                log_quality_issue(conn, dfi or None, "rejected_coverage",
                                  f"line {line_no}: {error}", row)
                print(f"  REJECTED line {line_no}: {error}")
                continue

            conn.execute(
                "INSERT OR REPLACE INTO dimension_coverage (dfi_code, dimension, "
                "coverage, source_url, as_of, notes, entered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (dfi, dimension, coverage, source_url, as_of,
                 (row.get("notes") or "").strip() or None, utc_now()))
            loaded += 1

    return loaded, rejected


def report(conn):
    """Print what we now know, and — more importantly — what we do not."""
    print("\nRules loaded per DFI and dimension")
    print("  (a dash means no rule; check the coverage table for what that means)")
    dims = list(DIMENSIONS)
    print(f"    {'DFI':<9} " + " ".join(f"{d[:9]:>10}" for d in dims))
    for dfi in DFIS:
        cells = []
        for d in dims:
            n = conn.execute(
                "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code = ? AND dimension = ?",
                (dfi, d)).fetchone()[0]
            cells.append(f"{n:>10}" if n else f"{'-':>10}")
        print(f"    {dfi:<9} " + " ".join(cells))

    gaps = conn.execute(
        "SELECT dfi_code, dimension FROM dimension_coverage "
        "WHERE coverage = 'not_documented' ORDER BY dfi_code, dimension").fetchall()
    print(f"\nUndocumented (DFI, dimension) pairs: {len(gaps)} of "
          f"{len(DFIS) * len(DIMENSIONS)}")
    by_dfi = {}
    for row in gaps:
        by_dfi.setdefault(row["dfi_code"], []).append(row["dimension"])
    for dfi, dimensions in sorted(by_dfi.items()):
        print(f"    {dfi:<9} {', '.join(dimensions)}")
    print("\n  These are gaps in what has been RESEARCHED, not findings about the")
    print("  DFIs. The matcher must report them as unknown — never as 'no' and")
    print("  never as 'yes'.")


def main():
    conn = get_connection()
    seed_dfis(conn)
    countries = valid_countries()
    print(f"Country vocabulary: {len(countries)} names "
          f"(tracker canonical spellings + config.EXTRA_COUNTRIES)\n")

    print(f"Loading {MANDATE_CSV.name} ...")
    rules_ok, rules_bad = load_rules(conn, countries)
    print(f"  {rules_ok} rules loaded, {rules_bad} rejected")

    print(f"Loading {COVERAGE_CSV.name} ...")
    cov_ok, cov_bad = load_coverage(conn)
    print(f"  {cov_ok} coverage rows loaded, {cov_bad} rejected")

    conn.commit()
    report(conn)
    conn.close()

    if rules_bad or cov_bad:
        print(f"\n{rules_bad + cov_bad} row(s) were rejected and are recorded in "
              f"the quality_issues table. Nothing was guessed at.")

    # This load wiped the whole table, including the rules evidence.py
    # derives from the deal tracker. Saying so beats leaving you to notice
    # later that the ticket-size evidence quietly vanished.
    print("\nNEXT STEP: run `python evidence.py`.")
    print("  This load replaced the entire mandate_rules table, which removed the")
    print("  derived rules built from the deal tracker. evidence.py rebuilds them.")


if __name__ == "__main__":
    main()
