"""test_loader.py — proves the loader rejects bad rows, and sanity-checks
what actually got loaded.

Run after load_mandates.py:
    python test_loader.py

Part 1 feeds deliberately broken rows to the validator and checks each is
refused for the right reason. Part 2 asks the loaded database a set of
questions whose answers we know from reading the source documents.
Nothing here writes to the database.
"""

from config import DFIS, DIMENSIONS, valid_countries
from database import get_connection
from load_mandates import _validate_rule

GOOD = {
    "dfi_code": "IFC", "dimension": "sector", "rule_class": "hard",
    "disposition": "eligible", "value": "Infrastructure", "value_min": "",
    "value_max": "", "weight": "", "provenance": "published",
    "source_url": "https://example.org/policy", "source_title": "Test",
    "as_of": "2026-01-01", "notes": "",
}


def bend(**changes):
    row = dict(GOOD)
    row.update(changes)
    return row


BAD_ROWS = [
    ("unknown DFI code", bend(dfi_code="KfW")),
    ("unknown dimension", bend(dimension="climate")),
    ("hard rule using a soft disposition", bend(disposition="preferred")),
    ("soft rule trying to exclude", bend(rule_class="soft", disposition="excluded", weight="2")),
    ("soft rule with no weight", bend(rule_class="soft", disposition="preferred")),
    ("hard rule carrying a weight", bend(weight="2")),
    ("misspelled sector", bend(value="Infrastructur")),
    ("misspelled country", bend(dimension="country", value="Kenyaa")),
    ("country that is really a region", bend(dimension="country", value="Regional — Africa")),
    ("categorical rule with a number range", bend(value_min="5", value_max="10")),
    ("ticket rule carrying a value", bend(dimension="ticket", value="big", value_min="5")),
    ("ticket rule with no range at all", bend(dimension="ticket", value="")),
    ("non-numeric ticket bound", bend(dimension="ticket", value="", value_min="ten million")),
    ("missing source", bend(source_url="")),
    ("blank source", bend(source_url="   ")),
    ("bare-year as_of", bend(as_of="2026")),
    ("empty as_of", bend(as_of="")),
    ("nonsense as_of", bend(as_of="soon")),
    ("bad provenance", bend(provenance="hearsay")),
    ("derived fact used as a hard gate", bend(provenance="derived")),
    ("ownership value not in vocabulary", bend(dimension="ownership", value="parastatal")),
    ("es_category not in vocabulary", bend(dimension="es_category", value="Category 1")),
]

# Rows that SHOULD pass, so we know the validator is not just refusing everything.
GOOD_ROWS = [
    ("a plain hard categorical rule", GOOD),
    ("a soft rule with a weight", bend(rule_class="soft", disposition="preferred", weight="2.5")),
    ("a ticket range", bend(dimension="ticket", value="", value_min="5000000", value_max="1e8")),
    ("an open-ended ticket floor", bend(dimension="ticket", value="", value_min="10000000")),
    ("a derived SOFT rule", bend(rule_class="soft", disposition="preferred",
                                 weight="1", provenance="derived")),
    ("Excel-style M/D/YYYY date", bend(as_of="4/1/2026")),
    ("a country with no deals in the tracker", bend(dimension="country", value="Dominica")),
]


def part1_validator():
    print("Part 1 — the validator refuses bad rows\n")
    countries = valid_countries()
    passed, failed = 0, []

    for description, row in GOOD_ROWS:
        values, error = _validate_rule(row, countries)
        if values and not error:
            passed += 1
            print(f"  PASS  [accepted] {description}")
        else:
            failed.append(description)
            print(f"  FAIL  [refused ] {description}\n           -> {error}")

    for description, row in BAD_ROWS:
        values, error = _validate_rule(row, countries)
        if error and not values:
            passed += 1
            print(f"  PASS  [refused ] {description}")
            print(f"           reason: {error}")
        else:
            failed.append(description)
            print(f"  FAIL  [accepted] {description} — the loader let it through")

    return passed, failed, len(GOOD_ROWS) + len(BAD_ROWS)


def part2_loaded_data(conn):
    """Questions whose answers we know from having read the sources."""
    print("\n\nPart 2 — the loaded data says what the sources say\n")
    checks = []

    def check(description, sql, expected, params=()):
        actual = conn.execute(sql, params).fetchone()[0]
        checks.append((description, actual == expected, expected, actual))

    # Checks about CURATED mandate facts must ignore the rules evidence.py
    # derives from the deal tracker, which live in the same table. Without
    # this, "AfDB has 54 eligible countries" starts counting the countries
    # AfDB happens to have lent in — a different question entirely.
    def check_curated(description, sql, expected, params=()):
        assert "FROM mandate_rules" in sql, "check_curated is for mandate_rules only"
        sql = sql.replace("FROM mandate_rules WHERE",
                          "FROM mandate_rules WHERE provenance='published' AND")
        check(description, sql, expected, params)

    # The country-confusion trap, straight from BII Appendix 2.
    check_curated("BII is eligible in Dominica",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='BII' "
          "AND dimension='country' AND value='Dominica'", 1)
    check_curated("BII is eligible in Dominican Republic (a different country)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='BII' "
          "AND dimension='country' AND value='Dominican Republic'", 1)

    # EBRD suspended Russia and Belarus; they must not be eligible.
    check_curated("EBRD has no rule making Russia eligible",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='EBRD' "
          "AND dimension='country' AND value='Russia'", 0)
    check_curated("EBRD has no rule making Belarus eligible",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='EBRD' "
          "AND dimension='country' AND value='Belarus'", 0)

    # AfDB lends to regional members only — shareholders are not borrowers.
    check_curated("AfDB has 54 eligible countries",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='AfDB' "
          "AND dimension='country'", 54)
    check_curated("AfDB is not 'eligible' in Japan (a non-regional shareholder)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='AfDB' "
          "AND dimension='country' AND value='Japan'", 0)

    # The hard/soft distinction is the whole point of the design.
    check_curated("IFC's sovereign restriction is a HARD exclusion",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='IFC' "
          "AND dimension='ownership' AND value='sovereign' "
          "AND rule_class='hard' AND disposition='excluded'", 1)
    check_curated("EBRD's state-sector cap is a SOFT deprioritization, not a ban",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='EBRD' "
          "AND dimension='ownership' AND value='sovereign' "
          "AND rule_class='soft' AND disposition='deprioritized'", 1)

    # Invariants that must hold across every row, forever.
    check("every rule has a non-empty source",
          "SELECT COUNT(*) FROM mandate_rules "
          "WHERE source_url IS NULL OR trim(source_url)=''", 0)
    check("every rule has a full YYYY-MM-DD as_of date",
          "SELECT COUNT(*) FROM mandate_rules WHERE as_of NOT LIKE '____-__-__'", 0)
    check("no derived fact is used as a hard gate",
          "SELECT COUNT(*) FROM mandate_rules "
          "WHERE provenance='derived' AND rule_class='hard'", 0)
    check("no soft rule is missing its weight",
          "SELECT COUNT(*) FROM mandate_rules "
          "WHERE rule_class='soft' AND (weight IS NULL OR weight<=0)", 0)

    # Coverage must be complete: silence about silence is the failure mode.
    check("every DFI/dimension pair has a coverage row",
          "SELECT COUNT(*) FROM dimension_coverage", len(DFIS) * len(DIMENSIONS))
    check("no closed_list or open_list claim is uncited",
          "SELECT COUNT(*) FROM dimension_coverage WHERE coverage<>'not_documented' "
          "AND (source_url IS NULL OR as_of IS NULL)", 0)

    # BII's own wording drives these two, and they must differ.
    check("BII countries are a CLOSED list (unlisted = excluded)",
          "SELECT COUNT(*) FROM dimension_coverage WHERE dfi_code='BII' "
          "AND dimension='country' AND coverage='closed_list'", 1)
    check("BII instruments are an OPEN list (unlisted = unknown)",
          "SELECT COUNT(*) FROM dimension_coverage WHERE dfi_code='BII' "
          "AND dimension='instrument' AND coverage='open_list'", 1)

    # Proparco's scope is "all developing countries as defined by the OECD
    # DAC". That rule was cited long before it could be enumerated; it is now
    # materialised from the DAC List of ODA Recipients, complete at 141 of 141.
    check_curated("Proparco's country list is materialised from the DAC list",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='Proparco' "
          "AND dimension='country'", 141)
    check("Proparco's country list is CLOSED (the DAC list enumerates the rule)",
          "SELECT COUNT(*) FROM dimension_coverage WHERE dfi_code='Proparco' "
          "AND dimension='country' AND coverage='closed_list'", 1)
    check_curated("Proparco is eligible in Kenya (an ODA recipient)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='Proparco' "
          "AND dimension='country' AND value='Kenya'", 1)
    check_curated("Proparco is not eligible in Japan (a DAC donor, not a recipient)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='Proparco' "
          "AND dimension='country' AND value='Japan'", 0)

    # No institution needs rule_not_materialised today, but the state must
    # survive: it is what stops the next cited-but-unenumerable rule from
    # being filed as "nobody looked".
    from load_mandates import COVERAGE_VALUES
    checks.append(("the rule_not_materialised state is still supported",
                   "rule_not_materialised" in COVERAGE_VALUES, True,
                   "rule_not_materialised" in COVERAGE_VALUES))

    # Sector focus is a statement of strategy, not a prohibition, so the
    # FMO and Proparco sector rules must be soft — a hard reading here
    # would wrongly exclude them from every deal outside three sectors.
    check_curated("no FMO sector rule is hard",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='FMO' "
          "AND dimension='sector' AND rule_class='hard'", 0)
    check_curated("no Proparco sector rule is hard",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='Proparco' "
          "AND dimension='sector' AND rule_class='hard'", 0)

    # FMO's country list is materialised from a narrower proxy than its
    # own rule, so absence must read as unknown, never as excluded.
    check("FMO's country list is open, not closed",
          "SELECT COUNT(*) FROM dimension_coverage WHERE dfi_code='FMO' "
          "AND dimension='country' AND coverage='open_list'", 1)
    check_curated("FMO is not eligible in a high-income country (Japan)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='FMO' "
          "AND dimension='country' AND value='Japan'", 0)

    # DFC's list really does include high-income countries — that is the
    # 2025 reauthorization, not a loading error, and the caveat is recorded.
    check_curated("DFC's country list includes Japan",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='DFC' "
          "AND dimension='country' AND value='Japan'", 1)
    check("DFC's high-income caveat is recorded in coverage notes",
          "SELECT COUNT(*) FROM dimension_coverage WHERE dfi_code='DFC' "
          "AND dimension='country' AND notes LIKE '%20 wealthiest%'", 1)

    # IFC may only invest in member countries, but the loaded list is one
    # short of the 186 the source states — so it must stay OPEN. A closed
    # list with a gap would wrongly exclude a genuine member, which is the
    # worst error this tool can make.
    check_curated("IFC has its member-country list loaded",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='IFC' "
          "AND dimension='country'", 185)
    check("IFC's country list is OPEN, not closed, because it is incomplete",
          "SELECT COUNT(*) FROM dimension_coverage WHERE dfi_code='IFC' "
          "AND dimension='country' AND coverage='open_list'", 1)
    check_curated("IFC is eligible in Kenya (a member)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='IFC' "
          "AND dimension='country' AND value='Kenya'", 1)
    check_curated("IFC has no country rule for Taiwan (not a member)",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='IFC' "
          "AND dimension='country' AND value='Taiwan'", 0)

    # IFC's sector page states expertise, not eligibility, so those rules
    # must rank rather than gate.
    check_curated("no IFC sector rule is hard",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='IFC' "
          "AND dimension='sector' AND rule_class='hard'", 0)
    check_curated("IFC's sector preferences are loaded",
          "SELECT COUNT(*) FROM mandate_rules WHERE dfi_code='IFC' "
          "AND dimension='sector' AND rule_class='soft'", 7)

    failed = []
    for description, ok, expected, actual in checks:
        if ok:
            print(f"  PASS  {description}")
        else:
            failed.append(description)
            print(f"  FAIL  {description}\n           expected {expected}, got {actual}")
    return len(checks) - len(failed), failed, len(checks)


def main():
    p1_passed, p1_failed, p1_total = part1_validator()
    conn = get_connection()
    p2_passed, p2_failed, p2_total = part2_loaded_data(conn)
    conn.close()

    total_passed = p1_passed + p2_passed
    total = p1_total + p2_total
    failed = p1_failed + p2_failed
    print(f"\n{total_passed}/{total} checks passed")
    if failed:
        print("\nFAILURES:")
        for f in failed:
            print(f"  - {f}")
        raise SystemExit(1)
    print("\nThe loader refuses every malformed rule, and the loaded rules match "
          "what the source documents actually say.")


if __name__ == "__main__":
    main()
