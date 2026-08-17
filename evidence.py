"""evidence.py — what the DFIs have ACTUALLY financed.

Run it to (re)generate the derived soft rules and print a coverage report:
    python evidence.py

IMPORTANT — run this AFTER load_mandates.py, never before. load_mandates.py
wipes the whole mandate_rules table; this script only ever deletes and
rewrites the rows it owns (provenance = 'derived'). The order is the same
idea as harmonize.py/dedupe.py in the deal tracker: a reload resets things
downstream, so downstream has to run again.

WHAT THIS IS FOR
----------------
A DFI's published mandate says what it CAN do. Its deal history says what
it actually DOES. Those are different questions and this file answers only
the second one, from your DFI Deal Flow Tracker, opened read-only.

Two rules are absolute here:

1. Evidence can only ever produce SOFT rules. What a DFI has not done is
   not evidence that it cannot — a DFI may simply not have been asked.
   The database enforces this (see the provenance CHECK in database.py).

2. "No deals found" and "no evidence available" are different claims and
   are never collapsed. BII, FMO and Proparco have no rows in the tracker
   at all, so for them the honest output is "we cannot see", not "zero".
"""

import csv
import sqlite3
from collections import defaultdict

from config import (DFIS, EVIDENCE_SINCE_YEAR, ES_MAP_CSV, INSTRUMENT_MAP_CSV,
                    MIN_DEALS_FOR_DERIVED_RULE, MIN_DEALS_FOR_TICKET_RULE,
                    MIN_SHARE_FOR_DERIVED_RULE, MIN_SHARE_FOR_ES_RULE,
                    REGIONAL_PREFIX,
                    EVIDENCE_ROW_FILTERS, TICKET_EVIDENCE_UNRELIABLE,
                    TRACKER_DB_PATH)
from database import get_connection, log_quality_issue, utc_now

# The tracker records an approval_date for most deals and only a fiscal
# year for the rest, so "the year of a deal" is the first of these that
# exists. Written once here and reused everywhere.
YEAR_SQL = ("COALESCE(CAST(strftime('%Y', approval_date) AS INTEGER), fiscal_year)")

# Rows whose country is a region bucket or a placeholder cannot be
# attributed to a place, so they are excluded from country evidence.
# They still count towards sector, instrument and ticket evidence.
REAL_COUNTRY_SQL = (f"canonical_country NOT LIKE '{REGIONAL_PREFIX}%' "
                    "AND canonical_country NOT IN ('Unclassified', 'Undisclosed')")


# ---------------------------------------------------------------------------
# Opening the tracker
# ---------------------------------------------------------------------------
def open_tracker():
    """Open the deal tracker READ-ONLY.

    mode=ro is not politeness — it makes it impossible for this project to
    corrupt the tracker, even through a bug. A write attempt raises.
    """
    if not TRACKER_DB_PATH.exists():
        raise FileNotFoundError(
            f"Cannot find the deal tracker at {TRACKER_DB_PATH}.\n"
            f"This project reads it for evidence. Check the path in config.py.")
    conn = sqlite3.connect(TRACKER_DB_PATH.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def tracker_as_of(tracker):
    """The date the tracker was last refreshed — the as_of for derived facts."""
    value = tracker.execute("SELECT MAX(scraped_at) FROM projects").fetchone()[0]
    return (value or "")[:10]


# ---------------------------------------------------------------------------
# The crosswalks
# ---------------------------------------------------------------------------
def _load_map(path, raw_column, canonical_column):
    """Read a mapping CSV into {(institution, raw): [canonical, ...]}.

    A blank canonical cell means "deliberately unmapped" and produces an
    empty list, which is different from the key being absent (which means
    "this raw value has never been seen"). Both are reported, separately.
    """
    mapping = defaultdict(list)
    seen = set()
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            institution = (row["institution"] or "").strip()
            raw = (row[raw_column] or "").strip()
            canonical = (row[canonical_column] or "").strip()
            if not institution or not raw:
                continue
            seen.add((institution, raw))
            if canonical:
                mapping[(institution, raw)].append(canonical)
    # Make sure deliberately-blank rows exist as empty lists.
    for key in seen:
        mapping.setdefault(key, [])
    return dict(mapping)


def instrument_map():
    return _load_map(INSTRUMENT_MAP_CSV, "raw_instrument", "canonical_instrument")


def es_map():
    return _load_map(ES_MAP_CSV, "raw_es_category", "canonical_es_category")


def check_mappings(tracker, conn=None):
    """Find raw values in the tracker that no mapping row covers.

    An unmapped value is silently invisible in every statistic below, so
    it gets logged rather than shrugged off.
    """
    # Only institutions in scope. The tracker also holds ADB and IDB Invest,
    # which are not among this project's seven DFIs — warning about their
    # unmapped values would just teach you to ignore this warning.
    in_scope = [name for name in
                (d["tracker_institution"] for d in DFIS.values()) if name]
    placeholders = ", ".join("?" * len(in_scope))

    problems = []
    for label, mapping, column in (
        ("instrument", instrument_map(), "instrument"),
        ("es_category", es_map(), "es_category"),
    ):
        rows = tracker.execute(
            f"SELECT institution, {column} AS value, COUNT(*) AS n FROM projects "
            f"WHERE {column} IS NOT NULL AND {YEAR_SQL} >= ? "
            f"AND institution IN ({placeholders}) "
            f"GROUP BY 1, 2", [EVIDENCE_SINCE_YEAR] + in_scope).fetchall()
        for row in rows:
            if (row["institution"], row["value"]) not in mapping:
                problems.append((label, row["institution"], row["value"], row["n"]))
                if conn is not None:
                    log_quality_issue(
                        conn, None, f"unmapped_{label}",
                        f"{row['institution']} {label} {row['value']!r} "
                        f"({row['n']} deals since {EVIDENCE_SINCE_YEAR}) is not in "
                        f"the mapping CSV, so it is invisible to the evidence layer.")
    return problems


# ---------------------------------------------------------------------------
# Asking the tracker questions
# ---------------------------------------------------------------------------
def _tracker_name(dfi_code):
    """The tracker's spelling for a DFI, or None if it holds no data for it."""
    return DFIS[dfi_code]["tracker_institution"]


def _row_filter(dfi_code):
    """Extra SQL narrowing an institution's rows to the right population.

    Returns '' for most institutions. See EVIDENCE_ROW_FILTERS in config.py —
    FMO's rows include public funds it manages for the Dutch government,
    which are genuine but answer a different question from "what does FMO
    do on its own account?".
    """
    clause = EVIDENCE_ROW_FILTERS.get(dfi_code)
    return f" AND ({clause})" if clause else ""


def _percentile(sorted_values, fraction):
    """Simple nearest-rank percentile. No numpy needed for four numbers."""
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, int(len(sorted_values) * fraction))
    return sorted_values[index]


def activity(tracker, dfi_code, country=None, sector=None,
             since=EVIDENCE_SINCE_YEAR):
    """How much has this DFI done, optionally in one country and/or sector?

    Returns None when the tracker holds no data for the DFI at all — the
    caller must render that as "no evidence available", never as zero.

    NOTE ON DUPLICATES: the tracker flags co-financed deals that appear
    once per institution. Those are NOT removed here, and that is correct:
    if IFC and EBRD both financed one project, each really did do a deal.
    Deduplication matters when totalling the market, not when describing
    one institution's own activity.
    """
    institution = _tracker_name(dfi_code)
    if institution is None:
        return None

    where = [f"institution = ?", f"{YEAR_SQL} >= ?"]
    params = [institution, since]
    if country is not None:
        where.append("canonical_country = ?")   # exact match, never fuzzy
        params.append(country)
    if sector is not None:
        where.append("canonical_sector = ?")
        params.append(sector)

    row = tracker.execute(
        f"SELECT COUNT(*) AS deals, "
        f"       SUM(CASE WHEN amount_usd IS NOT NULL THEN 1 ELSE 0 END) AS with_amount, "
        f"       COALESCE(SUM(amount_usd), 0) AS total_usd, "
        f"       MAX({YEAR_SQL}) AS latest_year, "
        f"       MIN({YEAR_SQL}) AS earliest_year "
        f"FROM projects WHERE {' AND '.join(where)}{_row_filter(dfi_code)}",
        params).fetchone()

    return {"deals": row["deals"], "deals_with_amount": row["with_amount"] or 0,
            "total_usd": row["total_usd"] or 0.0,
            "latest_year": row["latest_year"], "earliest_year": row["earliest_year"]}


def ticket_stats(tracker, dfi_code, country=None, sector=None,
                 since=EVIDENCE_SINCE_YEAR):
    """The DFI's deal-size distribution, in US dollars.

    This is the only source of ticket-size information in the project —
    no DFI publishes a citable minimum or maximum.
    """
    institution = _tracker_name(dfi_code)
    if institution is None:
        return None

    where = ["institution = ?", f"{YEAR_SQL} >= ?", "amount_usd > 0"]
    params = [institution, since]
    if country is not None:
        where.append("canonical_country = ?")
        params.append(country)
    if sector is not None:
        where.append("canonical_sector = ?")
        params.append(sector)

    values = [r[0] for r in tracker.execute(
        f"SELECT amount_usd FROM projects WHERE {' AND '.join(where)}"
        f"{_row_filter(dfi_code)} ORDER BY amount_usd", params)]

    if not values:
        return {"n": 0, "p10": None, "median": None, "p90": None,
                "smallest": None, "largest": None}
    return {"n": len(values),
            "p10": _percentile(values, 0.10),
            "median": _percentile(values, 0.50),
            "p90": _percentile(values, 0.90),
            "smallest": values[0], "largest": values[-1]}


def sector_mix(tracker, dfi_code, since=EVIDENCE_SINCE_YEAR):
    """{canonical_sector: deal count} for the DFI, or None if no data."""
    institution = _tracker_name(dfi_code)
    if institution is None:
        return None
    return {r["canonical_sector"]: r["n"] for r in tracker.execute(
        f"SELECT canonical_sector, COUNT(*) AS n FROM projects "
        f"WHERE institution = ? AND {YEAR_SQL} >= ? AND canonical_sector IS NOT NULL"
        f"{_row_filter(dfi_code)} GROUP BY 1", (institution, since))}


def instrument_mix(tracker, dfi_code, since=EVIDENCE_SINCE_YEAR):
    """{canonical_instrument: deal count}, using instrument_mapping.csv.

    Returns None if the tracker has no data for the DFI, and an empty dict
    if it has deals but no instrument field — which is the case for AfDB,
    where all 5,949 rows have a NULL instrument. Those are different
    answers and the caller must tell them apart.
    """
    institution = _tracker_name(dfi_code)
    if institution is None:
        return None
    mapping = instrument_map()
    counts = defaultdict(int)
    for row in tracker.execute(
        f"SELECT instrument, COUNT(*) AS n FROM projects "
        f"WHERE institution = ? AND {YEAR_SQL} >= ? AND instrument IS NOT NULL"
        f"{_row_filter(dfi_code)} GROUP BY 1", (institution, since)):
        for canonical in mapping.get((institution, row["instrument"]), []):
            counts[canonical] += row["n"]
    return dict(counts)


def es_mix(tracker, dfi_code, since=EVIDENCE_SINCE_YEAR):
    """{canonical_es_category: deal count}, using es_category_mapping.csv."""
    institution = _tracker_name(dfi_code)
    if institution is None:
        return None
    mapping = es_map()
    counts = defaultdict(int)
    for row in tracker.execute(
        f"SELECT es_category, COUNT(*) AS n FROM projects "
        f"WHERE institution = ? AND {YEAR_SQL} >= ? AND es_category IS NOT NULL"
        f"{_row_filter(dfi_code)} GROUP BY 1", (institution, since)):
        for canonical in mapping.get((institution, row["es_category"]), []):
            counts[canonical] += row["n"]
    return dict(counts)


def evidence_for(tracker, dfi_code, country=None, sector=None,
                 since=EVIDENCE_SINCE_YEAR):
    """The full evidence bundle for one DFI against one profile.

    This is the function the matcher (component 4) and the dashboards call.
    `available` is False when the tracker simply has no rows for this DFI;
    everything else is then None and must be shown as "no evidence
    available", never as zero activity.
    """
    if _tracker_name(dfi_code) is None:
        return {"dfi_code": dfi_code, "available": False,
                "reason": (f"The deal tracker holds no records for {dfi_code}, so "
                           f"nothing can be said about what it has financed. This "
                           f"is a gap in the data, not a finding about {dfi_code}."),
                "overall": None, "in_country": None, "in_sector": None,
                "in_country_and_sector": None, "ticket": None,
                "ticket_in_country": None, "sector_mix": None,
                "instrument_mix": None, "es_mix": None}

    bundle = {
        "dfi_code": dfi_code, "available": True, "reason": None,
        "overall": activity(tracker, dfi_code, since=since),
        "in_country": activity(tracker, dfi_code, country=country, since=since)
                      if country else None,
        "in_sector": activity(tracker, dfi_code, sector=sector, since=since)
                     if sector else None,
        "in_country_and_sector": activity(tracker, dfi_code, country=country,
                                          sector=sector, since=since)
                                 if (country and sector) else None,
        "ticket": ticket_stats(tracker, dfi_code, since=since),
        "ticket_in_country": ticket_stats(tracker, dfi_code, country=country,
                                          since=since) if country else None,
        "sector_mix": sector_mix(tracker, dfi_code, since=since),
        "instrument_mix": instrument_mix(tracker, dfi_code, since=since),
        "es_mix": es_mix(tracker, dfi_code, since=since),
    }
    return bundle


# ---------------------------------------------------------------------------
# Turning evidence into derived SOFT rules
# ---------------------------------------------------------------------------
def _weight_from_share(share):
    """Turn a share of a DFI's deals into a ranking weight between 1 and 3.

    Deliberately blunt. This is a nudge in an ordering, not a measurement,
    and pretending to more precision than that would be false comfort.
    """
    if share >= 0.40:
        return 3.0
    if share >= 0.20:
        return 2.0
    return 1.0


def build_derived_rules(tracker, as_of):
    """Generate the soft rules implied by observed deals.

    Every rule returned is soft, carries provenance='derived', and cites
    the tracker plus the exact deal count behind it.
    """
    source_url = TRACKER_DB_PATH.as_uri()
    rules = []

    def add(dfi, dimension, value, weight, title, notes,
            value_min=None, value_max=None):
        rules.append((dfi, dimension, "soft", "preferred", value, value_min,
                      value_max, weight, "derived", source_url, title, as_of, notes))

    for dfi_code in DFIS:
        if _tracker_name(dfi_code) is None:
            continue

        overall = activity(tracker, dfi_code)
        total = overall["deals"]
        if not total:
            continue

        # --- sectors the DFI actually lends into ------------------------
        for sector, count in sorted((sector_mix(tracker, dfi_code) or {}).items(),
                                    key=lambda kv: -kv[1]):
            share = count / total
            if count < MIN_DEALS_FOR_DERIVED_RULE or share < MIN_SHARE_FOR_DERIVED_RULE:
                continue
            add(dfi_code, "sector", sector, _weight_from_share(share),
                f"Deal tracker: {count} of {total} {dfi_code} deals since "
                f"{EVIDENCE_SINCE_YEAR}",
                f"{share:.0%} of {dfi_code}'s deals since {EVIDENCE_SINCE_YEAR} were "
                f"in this sector ({count} of {total}). Observed behaviour, not policy.")

        # --- instruments it actually uses -------------------------------
        mix = instrument_mix(tracker, dfi_code) or {}
        instrument_total = sum(mix.values())
        for instrument, count in sorted(mix.items(), key=lambda kv: -kv[1]):
            share = count / instrument_total if instrument_total else 0
            if count < MIN_DEALS_FOR_DERIVED_RULE or share < MIN_SHARE_FOR_DERIVED_RULE:
                continue
            # NB: the denominator is instrument MENTIONS, not deals. A single
            # EBRD "Debt + Equity" deal is evidence for two instruments, so
            # the mentions total legitimately exceeds the deal count. Calling
            # these "deals" would misstate the sample.
            add(dfi_code, "instrument", instrument, _weight_from_share(share),
                f"Deal tracker: {count} of {instrument_total} {dfi_code} instrument "
                f"mentions since {EVIDENCE_SINCE_YEAR}",
                f"{share:.0%} of {dfi_code}'s stated instruments since "
                f"{EVIDENCE_SINCE_YEAR} were this one ({count} of {instrument_total} "
                f"mentions; deals using two instruments count towards both). "
                f"Observed behaviour, not policy.")

        # --- the E&S risk levels it actually takes on -------------------
        # No institution here publishes a rule barring a risk category —
        # they all finance the top level, with more process. So E&S can
        # only ever be evidence: has this institution actually done deals
        # at this risk level? A DFI that has never closed a high-risk deal
        # is a weaker fit for one, without being ineligible.
        es = es_mix(tracker, dfi_code) or {}
        es_total = sum(es.values())
        for level, count in sorted(es.items(), key=lambda kv: -kv[1]):
            share = count / es_total if es_total else 0
            if count < MIN_DEALS_FOR_DERIVED_RULE or share < MIN_SHARE_FOR_ES_RULE:
                continue
            add(dfi_code, "es_category", level, _weight_from_share(share),
                f"Deal tracker: {count} of {es_total} {dfi_code} deals with a "
                f"disclosed E&S category since {EVIDENCE_SINCE_YEAR}",
                f"{share:.0%} of {dfi_code}'s deals that disclose an E&S category "
                f"sit at this risk level ({count} of {es_total}). Observed "
                f"behaviour, not policy — no institution here publishes a rule "
                f"barring a risk category.")

        # --- countries it is actually active in -------------------------
        for row in tracker.execute(
            f"SELECT canonical_country AS country, COUNT(*) AS n FROM projects "
            f"WHERE institution = ? AND {YEAR_SQL} >= ? AND {REAL_COUNTRY_SQL}"
            f"{_row_filter(dfi_code)} GROUP BY 1 HAVING n >= ?",
            (_tracker_name(dfi_code), EVIDENCE_SINCE_YEAR, MIN_DEALS_FOR_DERIVED_RULE)):
            share = row["n"] / total
            add(dfi_code, "country", row["country"],
                _weight_from_share(min(share * 5, 0.5)),
                f"Deal tracker: {row['n']} {dfi_code} deals since {EVIDENCE_SINCE_YEAR}",
                f"{dfi_code} has closed {row['n']} deals here since "
                f"{EVIDENCE_SINCE_YEAR}. An active presence, not an eligibility rule.")

        # --- the ticket sizes it actually writes ------------------------
        # ...unless the tracker's amounts for this institution are known
        # not to represent its own deal sizes. Saying nothing about ticket
        # size is a small loss; being confidently wrong about it would send
        # a user to the wrong institution.
        stats = ticket_stats(tracker, dfi_code)
        if dfi_code in TICKET_EVIDENCE_UNRELIABLE:
            continue
        if stats and stats["n"] >= MIN_DEALS_FOR_TICKET_RULE:
            add(dfi_code, "ticket", None, 2.0,
                f"Deal tracker: {stats['n']} {dfi_code} deals with a disclosed amount "
                f"since {EVIDENCE_SINCE_YEAR}",
                f"The middle 80% of {dfi_code}'s deals since {EVIDENCE_SINCE_YEAR} fall "
                f"between ${stats['p10']/1e6:,.1f}m and ${stats['p90']/1e6:,.1f}m "
                f"(median ${stats['median']/1e6:,.1f}m, n={stats['n']}). A deal outside "
                f"this range is unusual for {dfi_code}, NOT ineligible — no DFI "
                f"publishes a ticket limit.",
                # Rounded to whole dollars: these are percentiles of a few
                # thousand deals, and the trailing pennies are noise that
                # would only make the stored rule look more precise than it is.
                value_min=round(stats["p10"]), value_max=round(stats["p90"]))

    return rules


def write_derived_rules(conn, rules):
    """Replace the derived rows. Curated rows are never touched."""
    conn.execute("DELETE FROM mandate_rules WHERE provenance = 'derived'")
    conn.executemany(
        "INSERT INTO mandate_rules (dfi_code, dimension, rule_class, disposition, "
        "value, value_min, value_max, weight, provenance, source_url, source_title, "
        "as_of, notes, entered_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [rule + (utc_now(),) for rule in rules])
    conn.commit()


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def report(tracker, conn):
    print(f"\nEvidence window: deals approved {EVIDENCE_SINCE_YEAR} or later\n")
    print(f"    {'DFI':<9} {'deals':>7} {'countries':>10} {'sectors':>8} "
          f"{'instr.':>7} {'E&S':>6}   {'median ticket':>14}")
    for dfi_code in DFIS:
        if _tracker_name(dfi_code) is None:
            print(f"    {dfi_code:<9} {'—':>7} {'—':>10} {'—':>8} {'—':>7} {'—':>6}"
                  f"   {'no evidence available':>24}")
            continue
        overall = activity(tracker, dfi_code)
        countries = tracker.execute(
            f"SELECT COUNT(DISTINCT canonical_country) FROM projects WHERE "
            f"institution = ? AND {YEAR_SQL} >= ? AND {REAL_COUNTRY_SQL}"
            f"{_row_filter(dfi_code)}",
            (_tracker_name(dfi_code), EVIDENCE_SINCE_YEAR)).fetchone()[0]
        sectors = len(sector_mix(tracker, dfi_code) or {})
        instruments = len(instrument_mix(tracker, dfi_code) or {})
        es = len(es_mix(tracker, dfi_code) or {})
        stats = ticket_stats(tracker, dfi_code)
        median = (f"${stats['median']/1e6:,.1f}m" if stats and stats["median"] else "—")
        if dfi_code in TICKET_EVIDENCE_UNRELIABLE:
            median = f"({median}) NOT USED"
        print(f"    {dfi_code:<9} {overall['deals']:>7,} {countries:>10} {sectors:>8} "
              f"{instruments:>7} {es:>6}   {median:>14}")

    print("\n  '—' in the DFI row means the tracker holds no records for that")
    print("  institution. That is a gap in the data, not zero activity.")
    print("  A 0 in the instrument or E&S column means the DFI HAS deals but")
    print("  none carries a value this project can read — see the mapping CSVs.")

    for dfi_code, clause in EVIDENCE_ROW_FILTERS.items():
        institution = _tracker_name(dfi_code)
        if not institution:
            continue
        total = tracker.execute(
            f"SELECT COUNT(*) FROM projects WHERE institution = ? "
            f"AND {YEAR_SQL} >= ?", (institution, EVIDENCE_SINCE_YEAR)).fetchone()[0]
        kept = tracker.execute(
            f"SELECT COUNT(*) FROM projects WHERE institution = ? "
            f"AND {YEAR_SQL} >= ? AND ({clause})",
            (institution, EVIDENCE_SINCE_YEAR)).fetchone()[0]
        print(f"\n  NARROWED: {dfi_code} evidence uses {kept:,} of {total:,} rows "
              f"since {EVIDENCE_SINCE_YEAR}")
        print(f"    filter: {clause}")
        print(f"    The other {total - kept:,} rows are real disclosures but "
              f"answer a different question —")
        print(f"    see EVIDENCE_ROW_FILTERS in config.py for why, and delete "
              f"the entry to include them.")

    if TICKET_EVIDENCE_UNRELIABLE:
        print("\n  NOT USED: the tracker's amounts for these institutions do not")
        print("  represent the size of cheque they write, so no ticket rule is")
        print("  derived and the matcher reports their ticket size as unknown:")
        for dfi_code, reason in TICKET_EVIDENCE_UNRELIABLE.items():
            print(f"\n    {dfi_code}: {reason}")


def main():
    tracker = open_tracker()
    conn = get_connection()

    as_of = tracker_as_of(tracker)
    print(f"Deal tracker: {TRACKER_DB_PATH.name}, last refreshed {as_of} (read-only)")

    problems = check_mappings(tracker, conn)
    if problems:
        print(f"\n{len(problems)} raw value(s) in the tracker are not covered by a "
              f"mapping CSV and are invisible to the evidence layer:")
        for label, institution, value, n in problems:
            print(f"    {institution} {label} {value!r} ({n:,} deals)")
        print("  Add them to instrument_mapping.csv / es_category_mapping.csv.")

    # Record the suppressed ticket evidence in the database too, so the
    # reason survives outside this terminal output.
    for dfi_code, reason in TICKET_EVIDENCE_UNRELIABLE.items():
        log_quality_issue(conn, dfi_code, "ticket_evidence_suppressed", reason)

    rules = build_derived_rules(tracker, as_of)
    write_derived_rules(conn, rules)
    by_dimension = defaultdict(int)
    for rule in rules:
        by_dimension[rule[1]] += 1
    print(f"\n{len(rules)} derived soft rules written "
          f"({', '.join(f'{n} {d}' for d, n in sorted(by_dimension.items()))})")
    print("  All are SOFT and tagged provenance='derived'. None can exclude a DFI.")

    report(tracker, conn)
    conn.commit()
    conn.close()
    tracker.close()


if __name__ == "__main__":
    main()
