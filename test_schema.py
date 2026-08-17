"""test_schema.py — proves the database's guard rails actually bite.

Run it any time you change database.py:
    python test_schema.py

The whole test runs inside a transaction that is ROLLED BACK at the end,
so it never leaves anything in your database. The fixture rows are
deliberately labelled TEST FIXTURE / not-a-real-mandate so that if one
ever did survive a crash, nobody could mistake it for a real mandate fact.
"""

from database import get_connection

FIXTURE_SOURCE = "TEST FIXTURE — not a real mandate fact"
FIXTURE_DATE = "2026-01-01"

COLUMNS = ("dfi_code", "dimension", "rule_class", "disposition", "value",
           "value_min", "value_max", "weight", "source_url", "as_of", "entered_at")

# Each case: (description, should_it_load, the column values)
# A "base" valid row is defined once and each case bends exactly one thing,
# so a failure points at a single guard rail.
CASES = [
    # --- rows that SHOULD load ------------------------------------------
    ("hard categorical rule (a gate)",
     True,  ("IFC", "ownership", "hard", "excluded", "sovereign",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("soft categorical rule with a weight (a ranking nudge)",
     True,  ("IFC", "sector", "soft", "preferred", "Infrastructure",
             None, None, 2.0, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("hard ticket range, both ends",
     True,  ("IFC", "ticket", "hard", "eligible", None,
             5_000_000, 100_000_000, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("hard ticket range, open-ended upper end",
     True,  ("DFC", "ticket", "hard", "eligible", None,
             10_000_000, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),

    # --- guard 1: hard rules gate, soft rules rank ----------------------
    ("hard rule trying to use a soft disposition",
     False, ("IFC", "sector", "hard", "preferred", "Infrastructure",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("soft rule trying to exclude someone",
     False, ("IFC", "sector", "soft", "excluded", "Extractives",
             None, None, 2.0, FIXTURE_SOURCE, FIXTURE_DATE)),

    # --- guard 2: ticket is numeric, everything else is categorical -----
    ("ticket rule carrying a categorical value",
     False, ("IFC", "ticket", "hard", "eligible", "big",
             5_000_000, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("country rule with no value at all",
     False, ("IFC", "country", "hard", "eligible", None,
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("country rule smuggling in a numeric range",
     False, ("IFC", "country", "hard", "eligible", "Kenya",
             1.0, 2.0, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("ticket rule with neither end of the range",
     False, ("IFC", "ticket", "hard", "eligible", None,
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),

    # --- guard 3: ranges must run forwards ------------------------------
    ("ticket range that runs backwards (max below min)",
     False, ("IFC", "ticket", "hard", "eligible", None,
             100_000_000, 5_000_000, None, FIXTURE_SOURCE, FIXTURE_DATE)),

    # --- guard 4: weights belong to soft rules only ---------------------
    ("soft rule with no weight (could never affect a ranking)",
     False, ("IFC", "sector", "soft", "preferred", "Manufacturing",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("soft rule with a zero weight",
     False, ("IFC", "sector", "soft", "preferred", "Manufacturing",
             None, None, 0.0, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("hard rule carrying a weight (misunderstands what hard means)",
     False, ("IFC", "sector", "hard", "eligible", "Manufacturing",
             None, None, 2.0, FIXTURE_SOURCE, FIXTURE_DATE)),

    # --- guard 5: no mandate fact without provenance --------------------
    ("rule with a NULL source",
     False, ("IFC", "sector", "hard", "eligible", "Extractives",
             None, None, None, None, FIXTURE_DATE)),
    ("rule with a blank source",
     False, ("IFC", "sector", "hard", "eligible", "Extractives",
             None, None, None, "   ", FIXTURE_DATE)),
    ("rule with a NULL as_of date",
     False, ("IFC", "sector", "hard", "eligible", "Extractives",
             None, None, None, FIXTURE_SOURCE, None)),
    ("rule with a vague as_of date ('2026')",
     False, ("IFC", "sector", "hard", "eligible", "Extractives",
             None, None, None, FIXTURE_SOURCE, "2026")),

    # --- vocabulary and referential integrity ---------------------------
    ("rule for a DFI that is not in scope",
     False, ("KfW", "sector", "hard", "eligible", "Infrastructure",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("rule on a dimension that does not exist",
     False, ("IFC", "climate", "hard", "eligible", "yes",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
    ("rule with a made-up rule_class",
     False, ("IFC", "sector", "medium", "eligible", "Infrastructure",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),

    # --- duplicates ------------------------------------------------------
    # Same fact as the very first case, so it must be rejected as a dup.
    ("the exact same fact loaded a second time",
     False, ("IFC", "ownership", "hard", "excluded", "sovereign",
             None, None, None, FIXTURE_SOURCE, FIXTURE_DATE)),
]

INSERT = (f"INSERT INTO mandate_rules ({', '.join(COLUMNS)}) "
          f"VALUES ({', '.join('?' * len(COLUMNS))})")


def main():
    conn = get_connection()
    passed, failed = 0, []

    # Take manual control of transactions. Python's sqlite3 module only
    # opens one automatically before an INSERT, which means a SAVEPOINT
    # issued first sits OUTSIDE any transaction — and releasing an
    # outermost savepoint commits. That is how an earlier version of this
    # test left fixture rows behind. With isolation_level = None nothing
    # is implicit, and the explicit BEGIN below keeps every savepoint
    # safely nested inside one transaction we can throw away at the end.
    conn.isolation_level = None
    conn.execute("BEGIN")

    # Work against an empty rules table. Once real mandate facts are
    # loaded, a fixture like "IFC excludes sovereign" IS a real rule, and
    # the duplicate guard rightly rejects it — which would make this test
    # fail for a reason that has nothing to do with the guard rails. The
    # delete is inside the transaction we throw away, so your loaded data
    # is untouched.
    conn.execute("DELETE FROM mandate_rules")

    for description, should_load, values in CASES:
        # Each case gets its own savepoint so one accepted row does not
        # depend on, or pollute, the next case — except the duplicate
        # case, which needs the first row to still be there. Savepoints
        # released (not rolled back) keep that chain intact.
        conn.execute("SAVEPOINT case_start")
        try:
            conn.execute(INSERT, values + ("2026-01-01T00:00:00Z",))
            loaded = True
            error = None
        except Exception as exc:               # IntegrityError, mostly
            loaded = False
            error = str(exc)
            conn.execute("ROLLBACK TO case_start")
        conn.execute("RELEASE case_start")

        if loaded == should_load:
            passed += 1
            verdict = "accepted" if loaded else "refused "
            print(f"  PASS  [{verdict}] {description}")
        else:
            failed.append(description)
            if should_load:
                print(f"  FAIL  [refused ] {description}\n           -> {error}")
            else:
                print(f"  FAIL  [accepted] {description}"
                      f"\n           -> the database let a bad rule through")

    # Nothing from this test is allowed to survive.
    conn.execute("ROLLBACK")
    remaining = conn.execute(
        "SELECT COUNT(*) FROM mandate_rules WHERE source_url = ?",
        (FIXTURE_SOURCE,)).fetchone()[0]
    conn.close()

    print(f"\n{passed}/{len(CASES)} guard-rail checks passed")
    print(f"fixture rows left in the database: {remaining} (must be 0)")
    if failed or remaining:
        print("\nFAILURES:")
        for f in failed:
            print(f"  - {f}")
        raise SystemExit(1)
    print("\nAll guard rails hold. A mandate rule cannot be stored without a "
          "source and an as_of date, and cannot be ambiguous about whether "
          "it gates or ranks.")


if __name__ == "__main__":
    main()
