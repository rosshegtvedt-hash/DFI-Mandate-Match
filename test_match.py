"""test_match.py — checks the matcher gates on the right things and only
on the right things.

Run after evidence.py:
    python test_match.py

The interesting cases are all about what must NOT happen: a soft rule must
never exclude, an open list must never exclude, missing research must never
exclude, and observed deals must never exclude. Almost every serious bug
this tool could have is a wrongly-excluded DFI.
"""

from config import DFIS, TICKET_EVIDENCE_UNRELIABLE
from database import get_connection
from evidence import open_tracker
from match import PROFILE_DIMENSIONS, match, render, validate_profile

SYNTHETIC = "NOTLOADED"

BASE = {"country": "Kenya", "sector": "Infrastructure",
        "instrument": "Senior debt", "ticket": 25_000_000, "ownership": "private",
        "es_category": None}


def profile(**changes):
    p = dict(BASE)
    p.update(changes)
    return p


def main():
    conn = get_connection()
    tracker = open_tracker()
    checks = []

    def check(description, actual, expected):
        checks.append((description, actual == expected, expected, actual))

    def check_true(description, condition):
        checks.append((description, bool(condition), True, bool(condition)))

    def run(p):
        return match(p, conn=conn, tracker=tracker)

    def codes(results, key):
        return {r["dfi_code"] for r in results[key]}

    # -- the distinction the whole design exists for ---------------------
    print("Hard gate vs soft preference on the same question\n")
    sovereign = run(profile(ownership="sovereign"))
    check("IFC is ruled out for a sovereign deal",
          "IFC" in codes(sovereign, "excluded"), True)
    check("FMO is ruled out for a sovereign deal",
          "FMO" in codes(sovereign, "excluded"), True)
    check("Proparco is ruled out for a sovereign deal",
          "Proparco" in codes(sovereign, "excluded"), True)
    check("EBRD is NOT ruled out for a sovereign deal (its cap is a portfolio "
          "ceiling, not a ban)", "EBRD" in codes(sovereign, "eligible"), True)
    ebrd = next(r for r in sovereign["eligible"] if r["dfi_code"] == "EBRD")
    check_true("EBRD's sovereign deprioritization is applied as a negative",
               any(p["dimension"] == "ownership" and p["points"] < 0
                   for p in ebrd["positives"]))
    private = run(profile(ownership="private"))
    check("all seven survive a private-sector deal",
          len(private["eligible"]), len(DFIS))

    # -- closed lists DO exclude -----------------------------------------
    print("\nA list its own source calls exhaustive can exclude\n")
    brazil = run(profile(country="Brazil"))
    for dfi in ("BII", "AfDB", "EBRD"):
        check(f"{dfi} is ruled out in Brazil (not on its closed country list)",
              dfi in codes(brazil, "excluded"), True)
    check("DFC is not ruled out in Brazil (Brazil is on DFC's list)",
          "DFC" in codes(brazil, "eligible"), True)
    bii = next(r for r in brazil["excluded"] if r["dfi_code"] == "BII")
    check_true("the exclusion says the list is exhaustive",
               any("exhaustive" in e["reason"] for e in bii["exclusions"]))

    # -- everything else must NOT exclude --------------------------------
    print("\nWhat must never exclude anyone\n")

    # An open list: BII's instruments are 'without limitation'.
    pri = run(profile(instrument="Political risk insurance"))
    check("BII is not ruled out for an instrument its open list omits",
          "BII" in codes(pri, "eligible"), True)
    bii_pri = next(r for r in pri["eligible"] if r["dfi_code"] == "BII")
    check_true("and the omission is flagged as unknown, not silently passed",
               any(u["dimension"] == "instrument" for u in bii_pri["unknowns"]))

    # Proparco's DAC scope is now enumerated, so Brazil (an ODA recipient)
    # is a confirmation rather than an unknown...
    check("Proparco is not ruled out in Brazil (on the DAC list)",
          "Proparco" in codes(brazil, "eligible"), True)
    pro = next(r for r in brazil["eligible"] if r["dfi_code"] == "Proparco")
    check_true("and Brazil is confirmed against its published country list",
               any(c["dimension"] == "country" for c in pro["confirmations"]))
    # ...and a DAC donor is genuinely outside its scope.
    japan = run(profile(country="Japan"))
    check("Proparco IS ruled out in Japan, a DAC donor rather than a recipient",
          "Proparco" in codes(japan, "excluded"), True)

    # Undocumented research: IFC has no country rules at all.
    check("IFC is not ruled out by a country dimension nobody researched",
          "IFC" in codes(brazil, "eligible"), True)

    # Observed deals: a DFI with no deals in a country is not excluded.
    # EBRD has Kenya as a country of operations but zero deals there.
    kenya_ebrd = next(r for r in private["eligible"] if r["dfi_code"] == "EBRD")
    check_true("EBRD passes in Kenya despite having no deals there",
               kenya_ebrd["evidence"]["in_country"]["deals"] == 0)
    check("no derived rule ever appears as an exclusion",
          conn.execute("SELECT COUNT(*) FROM mandate_rules WHERE provenance='derived' "
                       "AND rule_class='hard'").fetchone()[0], 0)

    # -- ticket handling --------------------------------------------------
    print("\nDeal size ranks but never gates\n")
    huge = run(profile(ticket=2_000_000_000))
    check("a $2bn deal excludes nobody", len(huge["excluded"]), 0)
    ifc_huge = next(r for r in huge["eligible"] if r["dfi_code"] == "IFC")
    ticket_points = [p for p in ifc_huge["positives"] if p["dimension"] == "ticket"]
    check_true("a wildly outsized deal scores zero on ticket, not a negative",
               ticket_points and all(p["points"] == 0 for p in ticket_points))
    check_true("and says so without implying a restriction",
               any("not a restriction" in p["text"] for p in ticket_points))

    stretch = run(profile(ticket=400_000_000))
    ifc_stretch = next(r for r in stretch["eligible"] if r["dfi_code"] == "IFC")
    stretch_points = [p for p in ifc_stretch["positives"] if p["dimension"] == "ticket"]
    check_true("a deal just outside the usual range gets partial credit",
               stretch_points and 0 < stretch_points[0]["points"] < 2.0)

    # -- every claim is sourced -------------------------------------------
    print("\nNothing is asserted without a source\n")
    unsourced = []
    for results in (private, sovereign, brazil):
        for bucket in ("eligible", "excluded"):
            for r in results[bucket]:
                for item in r["exclusions"] + r["confirmations"]:
                    if not (item.get("citation") or item.get("source_url")):
                        unsourced.append((r["dfi_code"], item.get("dimension")))
                for p in r["positives"]:
                    if not p.get("citation"):
                        unsourced.append((r["dfi_code"], p.get("dimension")))
    check("every confirmation, exclusion and score line carries a citation",
          unsourced, [])

    # -- evidence now exists for all seven --------------------------------
    print("\nEvidence reaches the result for every institution\n")
    for dfi in DFIS:
        r = next(x for x in private["eligible"] if x["dfi_code"] == dfi)
        check(f"{dfi} carries evidence", r["evidence"]["available"], True)
        check_true(f"{dfi} reports a real deal count",
                   r["evidence"]["overall"]["deals"] > 0)

    # Deal sizes that do not represent the institution must not be scored.
    print("\nSuppressed deal-size evidence does not leak into the score\n")
    for dfi in TICKET_EVIDENCE_UNRELIABLE:
        r = next(x for x in private["eligible"] if x["dfi_code"] == dfi)
        check(f"{dfi} scores nothing on ticket",
              [p for p in r["positives"] if p["dimension"] == "ticket"], [])
        check_true(f"{dfi} reports ticket as unknown rather than guessing",
                   any(u["dimension"] == "ticket" for u in r["unknowns"]))

    # -- profile validation ------------------------------------------------
    print("\nBad profiles are refused, not guessed at\n")
    for description, bad in [
        ("a misspelled country", profile(country="Kenyaa")),
        ("a region used as a country", profile(country="Regional — Africa")),
        ("a sector outside the taxonomy", profile(sector="Renewables")),
        ("an instrument outside the taxonomy", profile(instrument="Mezzanine")),
        ("an ownership type outside the taxonomy", profile(ownership="parastatal")),
        ("an E&S category outside the taxonomy", profile(es_category="Category 1")),
        ("a negative ticket", profile(ticket=-5)),
        ("a non-numeric ticket", profile(ticket="twenty million")),
        ("an entirely empty profile", {d: None for d in PROFILE_DIMENSIONS}),
    ]:
        check_true(f"refuses {description}", bool(validate_profile(bad)))
    check("a good profile validates cleanly", validate_profile(BASE), [])

    # -- ordering ----------------------------------------------------------
    print("\nOrdering\n")
    scores = [r["score"] for r in private["eligible"]]
    check("the shortlist is sorted best-fit first", scores, sorted(scores, reverse=True))
    check("no DFI appears in both buckets",
          codes(private, "eligible") & codes(private, "excluded"), set())
    check("every DFI appears exactly once",
          len(private["eligible"]) + len(private["excluded"]), len(DFIS))

    # -- rendering doesn't crash on edge cases -----------------------------
    print("\nRendering\n")
    text = render(private, BASE)
    check_true("the report renders and names the caveat about '?'",
               "it is NOT a 'no'" in text)
    # The caveat is conditional: it appears only while some institution has
    # no tracker records. All seven are loaded now, so it should be absent —
    # and it must come back automatically if an institution is ever added to
    # scope before its loader exists.
    check("no ranking caveat is printed while every institution has evidence",
          "RANKING CAVEAT" in text, False)
    DFIS[SYNTHETIC] = {"name": "Institution with no loader yet", "type": "Bilateral",
                       "home": "—", "tracker_institution": None}
    try:
        caveated = render(match(BASE, conn=conn, tracker=tracker), BASE)
        check_true("the caveat returns as soon as one institution lacks evidence",
                   "RANKING CAVEAT" in caveated
                   and SYNTHETIC in caveated.split("RANKING CAVEAT")[1])
    finally:
        del DFIS[SYNTHETIC]
    check_true("the report renders for an all-excluded case",
               isinstance(render(run(profile(country="Kenyaa")), profile(
                   country="Kenyaa")), str))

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
    print("\nOnly published hard rules can exclude a DFI. Preferences, open lists, "
          "unenumerable rules, missing research and observed deals never do.")


if __name__ == "__main__":
    main()
