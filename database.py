"""database.py — creates and connects to the DFI-Mandate-Match database.

Run directly to (re)create the schema and seed the DFI roster:
    python database.py

Import from other modules to get a connection or log a problem:
    from database import get_connection, log_quality_issue

WHY THIS SCHEMA LOOKS SO STRICT
-------------------------------
The rule for this project is: never fabricate a mandate rule, and every
mandate fact carries a source and an as_of date. A rule you merely intend
to follow gets broken eventually. So the rules are written into the
database itself as CHECK constraints — SQLite physically refuses to store
a mandate fact with no source URL, or with no as_of date, or that fails
to declare whether it is a HARD gate or a SOFT preference.

That means a bug, a bad CSV row, or a moment of inattention produces a
loud error instead of a plausible-looking wrong answer.
"""

import json
import sqlite3
from datetime import datetime, timezone

from config import DB_PATH, DFIS, DIMENSIONS, DISPOSITIONS, RULE_CLASSES

# Small helper so the CHECK constraints below read as ('a','b','c') without
# hand-typing each list twice and letting the two copies drift apart.
def _sql_list(values):
    return ", ".join(f"'{v}'" for v in values)


SCHEMA = f"""
-- ---------------------------------------------------------------------
-- The institutions in scope. Seeded from config.DFIS.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dfis (
    dfi_code            TEXT PRIMARY KEY,   -- 'IFC', 'BII', ...
    name                TEXT NOT NULL,
    type                TEXT NOT NULL,      -- 'MDB' or 'Bilateral'
    home                TEXT,
    -- The matching spelling in the DFI Deal Flow Tracker's `institution`
    -- column, or NULL where the tracker holds no data for this DFI.
    -- NULL means "we cannot see its deals", NOT "it did no deals".
    tracker_institution TEXT
);

-- ---------------------------------------------------------------------
-- Every mandate fact, in one table.
-- ---------------------------------------------------------------------
-- One table rather than six means there is exactly ONE place where the
-- "must have a source and a date" rule is enforced, and it cannot be
-- forgotten when a new dimension is added later.
--
-- Read a row as a sentence:
--   dfi_code | disposition | value | in dimension     [rule_class]
--   FMO      | excluded    | sovereign | ownership    [hard]
--   BII      | preferred   | Africa    | country      [soft, weight 2.0]
CREATE TABLE IF NOT EXISTS mandate_rules (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    dfi_code     TEXT NOT NULL REFERENCES dfis (dfi_code),

    dimension    TEXT NOT NULL CHECK (dimension IN ({_sql_list(DIMENSIONS)})),

    -- The heart of the design. HARD rules gate (in or out). SOFT rules
    -- rank (up or down). Nothing is allowed to be ambiguous about which.
    rule_class   TEXT NOT NULL CHECK (rule_class IN ({_sql_list(RULE_CLASSES)})),
    disposition  TEXT NOT NULL CHECK (disposition IN ({_sql_list(DISPOSITIONS)})),

    -- Categorical rules use `value` (a country, sector, instrument, ...).
    value        TEXT,
    -- Numeric rules (dimension='ticket') use a US$ range instead.
    -- NULL on either side means "open-ended in that direction".
    value_min    REAL,
    value_max    REAL,

    -- SOFT rules only: how much this preference counts in the score.
    -- Higher = stronger preference. HARD rules must leave this NULL,
    -- because a gate has no strength — it either applies or it doesn't.
    weight       REAL,

    -- Where this fact came from, in kind. 'published' = stated in a
    -- document we can cite. 'derived' = computed from observed deals in
    -- the tracker. A derived fact may NEVER be a hard gate: what a DFI
    -- happens not to have done is not evidence that it cannot do it.
    provenance   TEXT NOT NULL DEFAULT 'published'
                 CHECK (provenance IN ('published', 'derived')),

    -- Provenance. Not optional, ever.
    source_url   TEXT NOT NULL,
    source_title TEXT,                  -- e.g. 'FMO Investment Criteria 2025'
    as_of        TEXT NOT NULL,         -- YYYY-MM-DD, the date the source states
    notes        TEXT,                  -- free text, e.g. an exception you must read
    entered_at   TEXT NOT NULL,         -- when this row was loaded

    -- --- Guard rails -------------------------------------------------
    -- 1. HARD rules gate; SOFT rules rank. No crossing over.
    CHECK (
        (rule_class = 'hard' AND disposition IN ('eligible', 'excluded'))
     OR (rule_class = 'soft' AND disposition IN ('preferred', 'deprioritized'))
    ),
    -- 2. Ticket rules are numeric ranges and carry no categorical value;
    --    every other dimension is the mirror image.
    CHECK (
        (dimension =  'ticket' AND value IS NULL
             AND (value_min IS NOT NULL OR value_max IS NOT NULL))
     OR (dimension <> 'ticket' AND value IS NOT NULL
             AND value_min IS NULL AND value_max IS NULL)
    ),
    -- 3. A range that runs backwards is a typo, not a mandate.
    CHECK (value_min IS NULL OR value_max IS NULL OR value_max >= value_min),
    -- 4. A soft rule with no weight cannot affect a ranking, so it is
    --    almost certainly a mistake. A hard rule with a weight is a
    --    misunderstanding of what hard means.
    CHECK (
        (rule_class = 'soft' AND weight IS NOT NULL AND weight > 0)
     OR (rule_class = 'hard' AND weight IS NULL)
    ),
    -- 5. THE NON-NEGOTIABLE ONE: no mandate fact without a real citation
    --    and a real as_of date. '____-__-__' is SQLite's LIKE pattern
    --    where _ matches any single character, so it enforces the shape
    --    YYYY-MM-DD.
    CHECK (length(trim(source_url)) > 0),
    CHECK (as_of LIKE '____-__-__'),
    -- 6. Observed behaviour can rank a DFI, but must never gate it.
    CHECK (NOT (provenance = 'derived' AND rule_class = 'hard'))
);

-- Stops the same fact being loaded twice.
--
-- This deliberately does NOT use a plain UNIQUE(...) constraint. SQLite
-- treats two NULLs as *different* values in a unique index, and every one
-- of our rows has NULLs by design (categorical rules leave value_min and
-- value_max empty; ticket rules leave value empty). A plain UNIQUE would
-- therefore have caught nothing at all — the test suite proved exactly
-- that. Folding NULL down to '' first makes the comparison behave the way
-- a person would expect.
-- provenance is part of the key because a published preference and an
-- observed pattern are two different claims that may happen to agree.
-- FMO's Criteria Memorandum says it favours energy; FMO's deal record
-- shows it too. Storing only one of those would throw away either the
-- citation or the confirmation. (The matcher counts agreement once —
-- see _soft_points in match.py — so this does not inflate any score.)
CREATE UNIQUE INDEX IF NOT EXISTS idx_rules_no_duplicates ON mandate_rules (
    dfi_code, dimension, rule_class, provenance,
    COALESCE(value, ''),
    COALESCE(CAST(value_min AS TEXT), ''),
    COALESCE(CAST(value_max AS TEXT), '')
);

-- ---------------------------------------------------------------------
-- What a MISSING rule means, per DFI and per dimension.
-- ---------------------------------------------------------------------
-- This table exists because "not listed" means different things in
-- different source documents, and guessing wrong invents a restriction
-- that does not exist.
--
--   closed_list     The eligible values are exhaustive. Anything not
--                   listed is genuinely EXCLUDED. (BII's Investment
--                   Policy: capital "will only be invested in" the
--                   countries in Appendix 2.)
--
--   open_list       The listed values are confirmed eligible, but the
--                   list does not claim to be complete. Anything not
--                   listed is UNKNOWN, not banned. (The same policy's
--                   instrument list says "including (without limitation)".)
--
--   rule_not_materialised
--                   We know and can cite the rule, but cannot enumerate
--                   the values it implies. Proparco's operating scope is
--                   "all developing countries as defined by the OECD DAC"
--                   — a real, cited constraint whose list we could not
--                   obtain. This is NOT the same as having no rule: we
--                   know Proparco is restricted, we just cannot say to
--                   what. The matcher must pass the DFI through and warn.
--
--   not_documented  We have no rules for this DFI on this dimension at
--                   all. The matcher must say so out loud rather than
--                   quietly passing or quietly failing the DFI.
--
-- Every (DFI, dimension) pair gets a row. A pair with no row is itself
-- treated as not_documented, so silence is never mistaken for a rule.
CREATE TABLE IF NOT EXISTS dimension_coverage (
    dfi_code    TEXT NOT NULL REFERENCES dfis (dfi_code),
    dimension   TEXT NOT NULL CHECK (dimension IN ({_sql_list(DIMENSIONS)})),
    coverage    TEXT NOT NULL
                CHECK (coverage IN ('closed_list', 'open_list',
                                    'rule_not_materialised', 'not_documented')),
    source_url  TEXT,                   -- NULL is allowed only when not_documented
    as_of       TEXT,
    notes       TEXT,
    entered_at  TEXT NOT NULL,
    PRIMARY KEY (dfi_code, dimension),
    -- A claim that a list is closed or open is itself a mandate fact, so
    -- it needs a citation. Only "we have nothing" may go uncited.
    CHECK (
        coverage = 'not_documented'
        OR (source_url IS NOT NULL AND length(trim(source_url)) > 0
            AND as_of LIKE '____-__-__')
    )
);

-- ---------------------------------------------------------------------
-- Anything that failed to load, or any gap worth knowing about.
-- ---------------------------------------------------------------------
-- Same philosophy as your other two projects: a row that fails validation
-- is logged here and NOT loaded. Nothing is guessed at, and nothing fails
-- silently.
CREATE TABLE IF NOT EXISTS quality_issues (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dfi_code    TEXT,
    issue_type  TEXT NOT NULL,          -- 'missing_source', 'unknown_sector', ...
    detail      TEXT NOT NULL,          -- human-readable explanation
    raw_row     TEXT,                   -- JSON snapshot of the offending input
    logged_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rules_dfi       ON mandate_rules (dfi_code);
CREATE INDEX IF NOT EXISTS idx_rules_dimension ON mandate_rules (dimension, rule_class);
"""


def get_connection() -> sqlite3.Connection:
    """Open a connection, creating the database and schema if needed."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # lets us read columns by name
    # SQLite ignores REFERENCES unless foreign keys are switched on for
    # the connection. Without this, a typo like 'PROPARCO' would load
    # happily and then match nothing.
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def utc_now() -> str:
    """Current UTC time as an ISO string, used for entered_at / logged_at."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_dfis(conn) -> None:
    """Load the roster from config.DFIS, replacing whatever is there.

    config.py is the source of truth for who is in scope, so this is
    always safe to re-run.
    """
    conn.executemany(
        "INSERT OR REPLACE INTO dfis (dfi_code, name, type, home, tracker_institution) "
        "VALUES (?, ?, ?, ?, ?)",
        [(code, d["name"], d["type"], d["home"], d["tracker_institution"])
         for code, d in DFIS.items()],
    )
    conn.commit()


def log_quality_issue(conn, dfi_code, issue_type, detail, raw_row=None) -> None:
    """Record a problem or a known gap. raw_row can be a dict; stored as JSON."""
    conn.execute(
        "INSERT INTO quality_issues (dfi_code, issue_type, detail, raw_row, logged_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            dfi_code,
            issue_type,
            detail,
            json.dumps(raw_row, default=str) if raw_row is not None else None,
            utc_now(),
        ),
    )


if __name__ == "__main__":
    conn = get_connection()
    seed_dfis(conn)
    n_dfis = conn.execute("SELECT COUNT(*) FROM dfis").fetchone()[0]
    n_rules = conn.execute("SELECT COUNT(*) FROM mandate_rules").fetchone()[0]
    conn.close()
    print(f"Database ready at {DB_PATH}")
    print(f"  {n_dfis} DFIs in scope, {n_rules} mandate rules loaded")
