"""test_evidence.py — checks the evidence layer tells the truth.

Run after evidence.py:
    python test_evidence.py

The point of most of these checks is the distinction the whole project
turns on: "no deals found" and "no evidence available" are different
claims. A tool that renders BII as "0 deals" is lying about the data.
"""

from config import DFIS, EVIDENCE_SINCE_YEAR, TICKET_EVIDENCE_UNRELIABLE
from database import get_connection
from evidence import (activity, es_mix, evidence_for, instrument_mix,
                      open_tracker, sector_mix, ticket_stats)

# All seven now have tracker records. BII, FMO and Proparco were added to
# the deal tracker after this project was built, which is why the
# "no evidence available" path below is now exercised with a synthetic
# institution instead of a real one — the guarantee still matters, and
# deleting the test because today's data happens not to trigger it would
# leave the next un-loaded institution unprotected.
WITH_DATA = ("IFC", "DFC", "EBRD", "AfDB", "BII", "FMO", "Proparco")
SYNTHETIC = "NOTLOADED"


def main():
    tracker = open_tracker()
    conn = get_connection()
    checks = []

    def check(description, actual, expected):
        checks.append((description, actual == expected, expected, actual))

    def check_true(description, condition, detail=""):
        checks.append((description, bool(condition), True,
                       bool(condition) if not detail else detail))

    print("The read-only guarantee\n")
    try:
        tracker.execute("CREATE TABLE should_not_exist (a INT)")
        checks.append(("the tracker cannot be written to", False, True, "WRITE SUCCEEDED"))
    except Exception:
        checks.append(("the tracker cannot be written to", True, True, True))

    print("\n'No evidence' is never rendered as 'no deals'\n")
    # Registered in scope but absent from the tracker — the state every
    # institution is in before its loader is written.
    DFIS[SYNTHETIC] = {"name": "Institution with no loader yet",
                       "type": "Bilateral", "home": "—",
                       "tracker_institution": None}
    try:
        bundle = evidence_for(tracker, SYNTHETIC, country="Kenya",
                              sector="Infrastructure")
        check("an unloaded institution reports available=False",
              bundle["available"], False)
        check("its overall activity is None, not 0", bundle["overall"], None)
        check("its ticket stats are None, not empty", bundle["ticket"], None)
        check_true("a reason is given in plain language",
                   bundle["reason"] and "gap in the data" in bundle["reason"])
        check("activity() returns None", activity(tracker, SYNTHETIC), None)
        check("ticket_stats() returns None", ticket_stats(tracker, SYNTHETIC), None)
        check("sector_mix() returns None", sector_mix(tracker, SYNTHETIC), None)
        check("instrument_mix() returns None", instrument_mix(tracker, SYNTHETIC), None)
    finally:
        del DFIS[SYNTHETIC]

    print("\nAll seven institutions now have tracker records\n")
    for dfi in WITH_DATA:
        check(f"{dfi} has evidence available",
              evidence_for(tracker, dfi)["available"], True)

    print("\nDFIs that do have data\n")
    for dfi in WITH_DATA:
        bundle = evidence_for(tracker, dfi, country="Kenya", sector="Infrastructure")
        check(f"{dfi}: available is True", bundle["available"], True)
        check_true(f"{dfi}: has deals in the window", bundle["overall"]["deals"] > 0)
        check_true(f"{dfi}: ticket median is a positive number",
                   bundle["ticket"]["median"] and bundle["ticket"]["median"] > 0)
        check_true(f"{dfi}: p10 <= median <= p90",
                   bundle["ticket"]["p10"] <= bundle["ticket"]["median"]
                   <= bundle["ticket"]["p90"])
        check_true(f"{dfi}: earliest deal in window is {EVIDENCE_SINCE_YEAR} or later",
                   bundle["overall"]["earliest_year"] >= EVIDENCE_SINCE_YEAR)

    print("\nMissing field vs missing institution\n")
    # AfDB has 5,949 deals and not one states an instrument. That must read
    # as an empty mix, NOT as None (which would mean "no such institution").
    # These three have deals but publish no instrument, so an empty mix is
    # the truthful answer. None would mean "no such institution".
    for dfi in ("AfDB", "BII", "FMO"):
        check(f"{dfi} instrument mix is empty, not None",
              instrument_mix(tracker, dfi), {})
    check("EBRD E&S mix is empty (EBRD discloses no category)",
          es_mix(tracker, "EBRD"), {})
    check_true("IFC E&S mix is populated", len(es_mix(tracker, "IFC")) > 0)
    check_true("Proparco instrument mix is populated",
               len(instrument_mix(tracker, "Proparco")) > 0)
    check_true("Proparco E&S mix is populated (A/B/C only; its B+ and IF-* "
               "classes are deliberately unmapped)",
               len(es_mix(tracker, "Proparco")) > 0)

    print("\nUnreliable deal sizes are suppressed, not quietly used\n")
    for dfi in TICKET_EVIDENCE_UNRELIABLE:
        check(f"{dfi} has no derived ticket rule",
              conn.execute("SELECT COUNT(*) FROM mandate_rules WHERE "
                           "dfi_code=? AND dimension='ticket'", (dfi,)).fetchone()[0], 0)
        check_true(f"{dfi}'s suppression reason is recorded in the database",
                   conn.execute("SELECT COUNT(*) FROM quality_issues WHERE "
                                "dfi_code=? AND issue_type='ticket_evidence_suppressed'",
                                (dfi,)).fetchone()[0] > 0)
        check_true(f"{dfi} ticket_stats() still returns numbers for display",
                   (ticket_stats(tracker, dfi) or {}).get("median"))
    for dfi in ("IFC", "EBRD", "AfDB", "DFC", "Proparco"):
        check(f"{dfi} does still get a derived ticket rule",
              conn.execute("SELECT COUNT(*) FROM mandate_rules WHERE "
                           "dfi_code=? AND dimension='ticket'", (dfi,)).fetchone()[0], 1)

    print("\nCountry filtering is exact, never fuzzy\n")
    # The trap from the analysis layer: these are different countries and a
    # LIKE-match would silently merge them.
    dom = activity(tracker, "IFC", country="Dominica")
    dom_rep = activity(tracker, "IFC", country="Dominican Republic")
    check_true("Dominica and Dominican Republic give different answers",
               dom["deals"] != dom_rep["deals"] or dom["deals"] == 0)
    check("a misspelled country returns 0 deals rather than guessing",
          activity(tracker, "IFC", country="Kenyaa")["deals"], 0)
    # Region buckets are not places and must not appear as countries.
    regional = conn.execute(
        "SELECT COUNT(*) FROM mandate_rules WHERE provenance='derived' "
        "AND dimension='country' AND (value LIKE 'Regional%' "
        "OR value IN ('Unclassified','Undisclosed'))").fetchone()[0]
    check("no derived country rule is a region bucket or placeholder", regional, 0)

    print("\nDerived rules obey the rules\n")
    check("every derived rule is soft",
          conn.execute("SELECT COUNT(*) FROM mandate_rules WHERE provenance='derived' "
                       "AND rule_class <> 'soft'").fetchone()[0], 0)
    check("no derived rule can exclude a DFI",
          conn.execute("SELECT COUNT(*) FROM mandate_rules WHERE provenance='derived' "
                       "AND disposition IN ('excluded','eligible')").fetchone()[0], 0)
    check("every derived rule cites the tracker and has an as_of date",
          conn.execute("SELECT COUNT(*) FROM mandate_rules WHERE provenance='derived' "
                       "AND (source_url IS NULL OR trim(source_url)='' "
                       "OR as_of NOT LIKE '____-__-__')").fetchone()[0], 0)
    # Stated generically rather than by naming institutions, so it keeps
    # holding as loaders are added or removed.
    loaded = {c for c, d in DFIS.items() if d["tracker_institution"]}
    derived_for = {r[0] for r in conn.execute(
        "SELECT DISTINCT dfi_code FROM mandate_rules WHERE provenance='derived'")}
    check("no derived rule exists for an institution absent from the tracker",
          sorted(derived_for - loaded), [])
    check("derived ticket rules exist for every institution whose amounts are "
          "usable, and only those",
          conn.execute(
              "SELECT COUNT(*) FROM mandate_rules WHERE provenance='derived' "
              "AND dimension='ticket' AND value_min IS NOT NULL "
              "AND value_max IS NOT NULL").fetchone()[0],
          len(loaded) - len(TICKET_EVIDENCE_UNRELIABLE))

    print("\nCurated rules were not disturbed\n")
    # Counted against the CSV rather than a hard-coded number, so adding
    # mandate facts does not break an unrelated test.
    import csv as _csv
    from config import MANDATE_CSV
    with open(MANDATE_CSV, encoding="utf-8-sig", newline="") as f:
        csv_rows = sum(1 for r in _csv.DictReader(f)
                       if (r.get("dfi_code") or "").strip())
    check("every curated rule in the CSV survived the derived-rule rebuild",
          conn.execute("SELECT COUNT(*) FROM mandate_rules "
                       "WHERE provenance='published'").fetchone()[0], csv_rows)

    print("\nThe numbers match a hand-written query\n")
    # Independent SQL, deliberately not reusing evidence.py's own helpers.
    raw = tracker.execute(
        "SELECT COUNT(*) FROM projects WHERE institution='IFC' "
        "AND COALESCE(CAST(strftime('%Y', approval_date) AS INTEGER), fiscal_year) >= ?",
        (EVIDENCE_SINCE_YEAR,)).fetchone()[0]
    check("IFC deal count matches an independent query",
          activity(tracker, "IFC")["deals"], raw)

    failed = []
    for description, ok, expected, actual in checks:
        if ok:
            print(f"  PASS  {description}")
        else:
            failed.append(description)
            print(f"  FAIL  {description}\n           expected {expected}, got {actual}")

    conn.close()
    tracker.close()
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    if failed:
        print("\nFAILURES:")
        for f in failed:
            print(f"  - {f}")
        raise SystemExit(1)
    print("\nThe evidence layer reports what the tracker actually contains, and "
          "never turns an absent institution into a zero.")


if __name__ == "__main__":
    main()
