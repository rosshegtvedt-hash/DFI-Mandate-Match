"""Central configuration for DFI-Mandate-Match.

Every constant the matcher needs lives here — file paths, the roster of
institutions in scope, and the controlled vocabularies. If you ever need
to add a DFI or change a path, this is the only file you touch.

Design note: the vocabularies below are NOT invented here. They are copied
from the DFI Deal Flow Tracker's harmonized fields so the two projects
speak the same language. A profile that says "Infrastructure" must mean
exactly what the tracker's canonical_sector means, or the evidence layer
would be comparing different things and silently returning nonsense.
"""

from pathlib import Path

# ---------------------------------------------------------------------------
# File locations
# ---------------------------------------------------------------------------
# Path(__file__).parent means "the folder this file lives in", so these
# paths work no matter which directory you run the scripts from.
PROJECT_ROOT = Path(__file__).parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "mandate_match.db"

# The curated mandate facts. This CSV is the source of truth for every
# mandate rule; load_mandates.py wipes and reloads the table from it.
MANDATE_CSV = PROJECT_ROOT / "mandate_rules.csv"

# Crosswalks from each institution's own vocabulary in the tracker to the
# controlled vocabularies below. Hand-maintained and editable, exactly
# like the tracker's sector_mapping.csv. A blank canonical column means
# "deliberately not mapped" — see the notes column in each file.
INSTRUMENT_MAP_CSV = PROJECT_ROOT / "instrument_mapping.csv"
ES_MAP_CSV = PROJECT_ROOT / "es_category_mapping.csv"

# ---------------------------------------------------------------------------
# The evidence layer: your existing DFI Deal Flow Tracker
# ---------------------------------------------------------------------------
# We open this database READ-ONLY. This project never writes to the
# tracker — it only asks it "what has this DFI actually financed?".
# The tracker is a sibling folder, so the path walks up one level.
TRACKER_DB_PATH = (
    PROJECT_ROOT.parent / "DFI Deal Tracker" / "data" / "dfi_tracker.db"
)

# ---------------------------------------------------------------------------
# Institutions in scope
# ---------------------------------------------------------------------------
# tracker_institution is the exact spelling used in the tracker's
# `institution` column, or None where the tracker has NO data for that
# DFI. None is meaningful and must never be treated as "did no deals":
# it means "we cannot see this DFI's deals", which is a different claim.
# The matcher is required to report it as missing evidence.
DFIS = {
    "IFC":      {"name": "International Finance Corporation",
                 "type": "MDB",       "home": "Multilateral (World Bank Group)",
                 "tracker_institution": "IFC"},
    "DFC":      {"name": "U.S. International Development Finance Corporation",
                 "type": "Bilateral", "home": "United States",
                 "tracker_institution": "DFC"},
    "BII":      {"name": "British International Investment",
                 "type": "Bilateral", "home": "United Kingdom",
                 "tracker_institution": "BII"},
    "Proparco": {"name": "Proparco (AFD Group)",
                 "type": "Bilateral", "home": "France",
                 "tracker_institution": "Proparco"},
    "FMO":      {"name": "FMO — Dutch Entrepreneurial Development Bank",
                 "type": "Bilateral", "home": "Netherlands",
                 "tracker_institution": "FMO"},
    "EBRD":     {"name": "European Bank for Reconstruction and Development",
                 "type": "MDB",       "home": "Multilateral",
                 "tracker_institution": "EBRD"},
    "AfDB":     {"name": "African Development Bank",
                 "type": "MDB",       "home": "Multilateral (Africa)",
                 "tracker_institution": "AfDB"},
}

# Convenience: which DFIs we can show deal evidence for, and which we cannot.
DFIS_WITH_EVIDENCE = [c for c, d in DFIS.items() if d["tracker_institution"]]
DFIS_WITHOUT_EVIDENCE = [c for c, d in DFIS.items() if not d["tracker_institution"]]

# Caveat carried into the dashboards: the tracker's AfDB rows come from
# MapAfrica, which covers the whole bank including sovereign operations —
# not just its private-sector window. Read AfDB evidence with that in mind.
EVIDENCE_CAVEATS = {
    "AfDB": ("Tracker rows come from MapAfrica and cover the whole bank, "
             "including sovereign operations, not only the private-sector window."),
    "EBRD": ("Tracker rows are the annual 'Projects overview' release; the "
             "instrument field is coarse (Debt/Equity/Guarantee)."),
    # The one caveat that can actively mislead if forgotten. Every other
    # institution's feed aims at completeness; Proparco's does not.
    "Proparco": ("Tracker rows come from AFD's open-data release, which covers "
                 "only projects signed from 2014 onwards AND only those where "
                 "the client authorised disclosure. Proparco counts and totals "
                 "are a FLOOR, not a complete picture, and are not comparable "
                 "like-for-like with IFC/EBRD/AfDB volumes."),
    "BII": ("Tracker rows carry no instrument or E&S category. Amounts were "
            "corrected in August 2026 — they previously stated facility "
            "envelopes rather than BII's own participation."),
    "FMO": ("Tracker rows carry no instrument or E&S category. FMO's tracker "
            "records cover both its own balance sheet and the public funds it "
            "manages for the Dutch government; the evidence here is narrowed "
            "to FMO's own account (825 of 1,386 rows since 2016)."),
}

# ---------------------------------------------------------------------------
# Where observed deal sizes must NOT be used
# ---------------------------------------------------------------------------
# Ticket size is the one thing no DFI publishes, so it comes entirely from
# observed deals — which makes it the easiest number to get badly wrong.
# For these institutions the tracker's amounts do not represent the size of
# cheque the institution actually writes, so evidence.py refuses to derive
# a ticket rule for them and the matcher reports ticket as unknown. Being
# silent about deal size is a small loss; being confidently wrong about it
# would send a user to the wrong institution.
#
# Remove an entry here once the underlying loader is fixed, then re-run
# evidence.py.
# Empty as of 2026-08-13. Both previous entries were resolved by fixing the
# tracker's loaders rather than by working around them here:
#   BII  — amounts were IATI activity totals that stated facility size rather
#          than BII's share (largest row $1,625m, 2016+ total $59.9bn). Now
#          $400m and $26.7bn, consistent with £1.8bn of commitments a year.
#   FMO  — the loader was reading FMO's IATI feed, which publishes only the
#          funds FMO manages for the Dutch state. Now sourced from FMO's own
#          project data, with the fund recorded per row.
# The mechanism stays because the next loader will need it.
TICKET_EVIDENCE_UNRELIABLE = {}

# ---------------------------------------------------------------------------
# Narrowing an institution's evidence to the right population
# ---------------------------------------------------------------------------
# A SQL fragment ANDed onto every evidence query for that institution.
#
# FMO's tracker rows cover both its own balance sheet and the public funds it
# MANAGES for the Dutch government (MASSIF, Building Prospects, Access to
# Energy, DFCD, Mobilising Finance for Forests, Ventures). Those funds have
# their own mandates, their own windows and much smaller cheques. This tool
# answers "would this institution finance my deal on its own account?", so
# the managed funds are excluded — mixing them in halves FMO's apparent deal
# size (median $8.9m blended vs $15.0m own-account) and tilts its sector mix
# towards financial inclusion.
#
# The excluded rows are real and are reported as such by evidence.py, not
# silently dropped. Delete the entry to include them.
EVIDENCE_ROW_FILTERS = {
    "FMO": "description = 'Fund: FMO'",
}

# ---------------------------------------------------------------------------
# Controlled vocabularies
# ---------------------------------------------------------------------------
# THE 14 CANONICAL SECTORS. Copied verbatim from the tracker's
# canonical_sector column (see its sector_mapping.csv). verify.py checks
# this list still matches the tracker, so drift gets caught rather than
# quietly producing zero matches.
SECTORS = (
    "Agribusiness & Food",
    "Digital & Telecom",
    "Extractives",
    "Financial Institutions",
    "Health & Education",
    "Infrastructure",
    "Investment Funds",
    "Manufacturing",
    "Other / Multi-sector",
    "Public Sector",
    "Services",
    "Tourism, Retail & Property",
    "Unclassified",
    "Undisclosed",
)

# COUNTRIES a mandate rule may name.
#
# The country vocabulary is the tracker's 174 canonical_country values
# PLUS the list below. That "plus" matters: a DFI can be mandated in a
# country that has never appeared in a single deal. BII's Investment
# Policy makes Dominica, Kiribati, Nauru, Niue, Palau, Tokelau, Tuvalu,
# Micronesia and Wallis and Futuna eligible, and none of them are in the
# tracker. Validating mandate rules against the tracker alone would have
# silently deleted nine real eligibilities.
#
# So: the tracker defines how we SPELL a country, never which countries
# exist. Spellings here match the tracker's conventions exactly, because
# every join between the two projects is exact-match — never fuzzy.
EXTRA_COUNTRIES = (
    # Small states in BII's Investment Policy, Appendix 2. None has ever
    # appeared in a tracker deal, which is exactly why they must be listed
    # here — otherwise nine real eligibilities vanish.
    "Dominica",             # NB: not Dominican Republic. Different country.
    "Kiribati",
    "Micronesia",
    "Nauru",
    "Niue",
    "Palau",
    "Tokelau",
    "Tuvalu",
    "Wallis and Futuna",

    # High-income countries and overseas territories that appear on DFC's
    # "where we work" list. DFC gained access to these under the DFC
    # Modernization and Reauthorization Act of 2025, for a restricted set
    # of sectors. They are not development markets in the usual sense, but
    # DFC does list them, so the vocabulary has to be able to say so.
    "Anguilla", "Aruba", "Austria", "Belgium", "Bermuda", "Cook Islands",
    u"Curaçao", "Denmark", "Faroe Islands", "Finland", "French Guiana",
    "French Polynesia", "Germany", "Gibraltar", "Greenland", "Guadeloupe",
    "Guernsey", "Isle of Man", "Italy", "Japan", "Jersey", "Luxembourg",
    "Malta", "Martinique", "New Caledonia", "Northern Ireland", "Norway",
    "Portugal", u"Saint Barthélemy", "Saint Martin", "Sint Maarten",
    "Spain", "Taiwan", "Turks and Caicos Islands", "United Kingdom",

    # World Bank-classified developing countries that no DFI in the tracker
    # has financed, so they never acquired a canonical spelling there.
    "Cuba",

    # High-income IFC member countries. IFC's charter lets it invest in any
    # member; in practice it invests in the developing ones. The vocabulary
    # has to be able to name them either way.
    "Australia", "Brunei Darussalam", "Canada", "Iceland", "New Zealand",
    "Qatar", "Sweden",

    # On the OECD DAC List of ODA Recipients but nowhere else in the data.
    # Both are needed so Proparco's DAC-derived country list is complete at
    # 141 of 141 — which is what makes it safe to treat as a closed list.
    "North Korea",
    "Saint Helena",
)

# The tracker's "Regional — Africa" style values are portfolio bookkeeping
# for multi-country deals, not places a project can be located. A profile
# may not name one, and a mandate rule may not either.
REGIONAL_PREFIX = "Regional"


def valid_countries():
    """The full set of country names a rule or a profile may use.

    Reads the tracker for its canonical spellings and adds the extras
    above. Kept as a function, not a constant, so it always reflects the
    tracker as it is now rather than as it was when this file was written.
    """
    import sqlite3
    conn = sqlite3.connect(TRACKER_DB_PATH.as_uri() + "?mode=ro", uri=True)
    tracker_names = {
        row[0] for row in
        conn.execute("SELECT DISTINCT canonical_country FROM projects")
        if row[0] and not row[0].startswith(REGIONAL_PREFIX)
        and row[0] not in ("Unclassified", "Undisclosed")
    }
    conn.close()
    return tracker_names | set(EXTRA_COUNTRIES)


# Instrument types a project profile can ask for. Deliberately a SHORT
# list of the economically distinct products, not the tracker's 25 raw
# spellings — "Debt", "Loan" and "Direct Lending" are the same product
# described by three institutions. evidence.py maps the raw spellings
# onto these.
INSTRUMENTS = (
    "Senior debt",
    "Subordinated / mezzanine debt",
    "Equity",
    "Guarantee",
    "Political risk insurance",
    "Local currency debt",
    "Technical assistance / grant",
)

# Who the DFI would be contracting with. This matters more than any other
# single field: several bilateral DFIs are barred from sovereign exposure
# outright, so it is usually a HARD constraint.
#   sovereign      — the state, or state-guaranteed
#   sub-sovereign  — a municipality or state-owned enterprise, no sovereign guarantee
#   private        — a private company or project company
OWNERSHIP_TYPES = ("sovereign", "sub-sovereign", "private")

# Environmental & social risk levels.
#
# These are deliberately NOT the IFC A/B/C labels, even though IFC's scale
# is the de facto standard. The institutions genuinely do not share one
# scale, and naming the levels after any single institution's would smuggle
# in a false equivalence:
#
#   IFC       A / B / C            + FI-1 / FI-2 / FI-3
#   DFC       A / B / C            + FI-A / FI-B / FI-C
#   AfDB      1 / 2 / 3            + 4 (FI-A / FI-B / FI-C)
#   Proparco  A / B+ / B / C       — FOUR direct levels, not three
#
# AFD (Proparco's parent) classifies into "High risks (A), Substantial
# risks (B+), Moderate risks (B) or Low risks (C)". That "Substantial" step
# exists nowhere else here, so a three-level vocabulary would have forced
# 122 Proparco deals into either High or Moderate — a judgement no source
# supports. Hence four direct levels plus three financial-intermediary ones.
#
# Each institution's own categories are mapped onto these levels using that
# institution's OWN published definition of the risk it represents (see
# es_category_mapping.csv). No cross-institution equivalence is asserted:
# we are not claiming AfDB Category 1 "is" IFC Category A, only that each
# institution describes its own top class in terms of significant adverse
# impacts.
ES_CATEGORIES = ("High", "Substantial", "Moderate", "Low",
                 "FI high", "FI moderate", "FI low")

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# The evidence window
# ---------------------------------------------------------------------------
# Revealed preference means "what does this DFI do NOW", so evidence is
# drawn from deals approved in this year or later. The tracker goes back
# to 1960, but a 1991 EBRD commitment says nothing about today's appetite.
# 2016 keeps a usable sample for every institution with tracker data
# (EBRD 4,147 deals, IFC 2,596, AfDB 1,949, DFC 927).
EVIDENCE_SINCE_YEAR = 2016

# A derived rule is only generated when there are at least this many
# deals behind it. Below that, a "pattern" is noise.
MIN_DEALS_FOR_DERIVED_RULE = 3
MIN_DEALS_FOR_TICKET_RULE = 20

# A sector or instrument must account for at least this share of a DFI's
# deals in the window before it counts as a revealed preference.
MIN_SHARE_FOR_DERIVED_RULE = 0.10

# ...except for E&S risk level, where the share floor is deliberately not
# applied. There are only about six risk levels, so a below-average share
# does not mean "does not do these": IFC has closed 121 high-risk deals
# since 2016 — more than Proparco's 75 — but they are 4.7% of its book
# against Proparco's 24.6%, so a 10% floor would have said IFC does no
# high-risk business at all. The deal-count floor still applies, and the
# weight is still derived from share, so IFC earns a weak +1.0 and
# Proparco a stronger +2.0. Both true, and in the right order.
MIN_SHARE_FOR_ES_RULE = 0.0

# ---------------------------------------------------------------------------
# The core principle, encoded
# ---------------------------------------------------------------------------
# HARD constraints are a binary filter: a DFI either can do the deal or is
# ruled out. SOFT preferences never rule anyone out — they only move a
# surviving DFI up or down the ranking. The database enforces that every
# rule declares which one it is (see database.py).
RULE_CLASSES = ("hard", "soft")

# What a rule does. The pairing is enforced in the schema:
#   hard -> eligible | excluded          (gates)
#   soft -> preferred | deprioritized    (ranks)
DISPOSITIONS = ("eligible", "excluded", "preferred", "deprioritized")

# The dimensions of a project profile a rule can speak to.
DIMENSIONS = ("country", "sector", "instrument", "ticket", "ownership", "es_category")

# 'ticket' is the only numeric dimension (a US$ range); every other
# dimension matches a categorical value. The schema enforces this too.
NUMERIC_DIMENSIONS = ("ticket",)
