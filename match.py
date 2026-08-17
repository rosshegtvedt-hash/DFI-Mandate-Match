"""match.py — the matching engine.

Give it a project profile; get back a ranked, justified shortlist of which
DFIs can and would plausibly finance it.

Try it from the terminal:
    python match.py --country Kenya --sector Infrastructure --instrument "Senior debt" ^
                    --ticket 25000000 --ownership private

HOW IT WORKS — two stages, deliberately kept apart
--------------------------------------------------
STAGE 1, the HARD filter, is a yes/no gate. A DFI is ruled out only when a
published rule says so: either an explicit exclusion (IFC cannot take
sovereign-guaranteed exposure), or a value missing from a list that its own
source says is exhaustive (BII's Investment Policy says capital "will only
be invested in" its Appendix 2 countries). Nothing else can exclude anyone.

STAGE 2, the SOFT score, only ever reorders the survivors. Preferences move
a DFI up, deprioritizations move it down, and neither can rule anyone out.

WHY THE SEPARATION MATTERS
--------------------------
IFC's sovereign restriction and EBRD's are not the same animal. IFC's
Articles bar a government guarantee outright — a gate. EBRD's Agreement
caps state-sector operations at 40% of the portfolio — a ceiling to compete
against, not a ban. A tool that scored both as "no sovereign" would be
flatly wrong about EBRD. Here the first is hard and the second is soft.

WHAT IT WILL NEVER DO
---------------------
Invent a reason. Every line of justification is a stored rule with a source
URL and an as_of date. Where nothing is known, it says so — "unknown" is a
first-class outcome, never quietly converted into a pass or a fail.
"""

import argparse
import sqlite3

from config import (DFIS, ES_CATEGORIES, EVIDENCE_SINCE_YEAR, INSTRUMENTS,
                    TICKET_EVIDENCE_UNRELIABLE,
                    OWNERSHIP_TYPES, SECTORS, valid_countries)
from database import get_connection
from evidence import evidence_for, open_tracker

# The dimensions a profile can specify, in the order they are reported.
PROFILE_DIMENSIONS = ("country", "sector", "instrument", "ticket", "ownership",
                      "es_category")

# How far outside a DFI's observed ticket range still counts as a partial
# match. A deal 3x its usual maximum is a stretch, not a different universe;
# beyond that the observed range says nothing useful.
TICKET_STRETCH_FACTOR = 3.0
TICKET_STRETCH_CREDIT = 0.4


# ---------------------------------------------------------------------------
# The profile
# ---------------------------------------------------------------------------
def validate_profile(profile):
    """Check a profile against the controlled vocabularies.

    Returns a list of error strings; empty means the profile is usable.
    Unknown values are rejected, never quietly corrected — a profile that
    says "Kenyaa" must fail loudly, not silently match nothing.
    """
    errors = []
    country = profile.get("country")
    if country and country not in valid_countries():
        errors.append(f"country {country!r} is not a recognised country name")

    for key, vocabulary in (("sector", SECTORS), ("instrument", INSTRUMENTS),
                            ("ownership", OWNERSHIP_TYPES),
                            ("es_category", ES_CATEGORIES)):
        value = profile.get(key)
        if value and value not in vocabulary:
            errors.append(f"{key} {value!r} is not one of: {', '.join(vocabulary)}")

    ticket = profile.get("ticket")
    if ticket is not None:
        try:
            if float(ticket) <= 0:
                errors.append("ticket must be a positive amount in US dollars")
        except (TypeError, ValueError):
            errors.append(f"ticket {ticket!r} is not a number")

    if not any(profile.get(d) for d in PROFILE_DIMENSIONS):
        errors.append("the profile is empty — give at least one of "
                      + ", ".join(PROFILE_DIMENSIONS))
    return errors


# ---------------------------------------------------------------------------
# Reading the rulebook
# ---------------------------------------------------------------------------
def load_rules(conn):
    """All rules, grouped as {(dfi_code, dimension): [row, ...]}."""
    grouped = {}
    for row in conn.execute("SELECT * FROM mandate_rules"):
        grouped.setdefault((row["dfi_code"], row["dimension"]), []).append(row)
    return grouped


def load_coverage(conn):
    """What a MISSING rule means, as {(dfi_code, dimension): row}."""
    return {(row["dfi_code"], row["dimension"]): row
            for row in conn.execute("SELECT * FROM dimension_coverage")}


def _cite(rule):
    """A short, human-readable citation for one rule."""
    title = rule["source_title"] or rule["source_url"]
    return f"{title} (as of {rule['as_of']})"


def _matches(rule, value, dimension):
    """Does this rule speak to this profile value?"""
    if dimension == "ticket":
        low, high = rule["value_min"], rule["value_max"]
        if low is not None and value < low:
            return False
        if high is not None and value > high:
            return False
        return True
    return rule["value"] == value


# ---------------------------------------------------------------------------
# Stage 1 — the hard filter
# ---------------------------------------------------------------------------
def _hard_verdict(rules, coverage, dimension, value):
    """Decide one dimension for one DFI. Returns (outcome, detail).

    outcome is one of:
        'pass'      a published rule says this value is fine
        'exclude'   a published rule rules the DFI out
        'unknown'   nothing published covers this; the DFI is NOT excluded
    """
    hard_rules = [r for r in rules if r["rule_class"] == "hard"]
    exclusions = [r for r in hard_rules if r["disposition"] == "excluded"]
    eligibles = [r for r in hard_rules if r["disposition"] == "eligible"]

    # An explicit exclusion always wins, whatever else is on file.
    for rule in exclusions:
        if _matches(rule, value, dimension):
            return "exclude", {
                "reason": f"{rule['value']} is explicitly excluded",
                "citation": _cite(rule), "source_url": rule["source_url"],
                "notes": rule["notes"]}

    for rule in eligibles:
        if _matches(rule, value, dimension):
            return "pass", {
                "reason": f"{value} is on the eligible list",
                "citation": _cite(rule), "source_url": rule["source_url"],
                "notes": rule["notes"]}

    # Nothing matched. What that means depends entirely on whether the
    # source claimed its list was complete — the whole point of the
    # dimension_coverage table.
    kind = coverage["coverage"] if coverage else "not_documented"

    if kind == "closed_list" and eligibles:
        return "exclude", {
            "reason": f"{value} is not on the eligible list, and the source states "
                      f"the list is exhaustive",
            "citation": (coverage["source_url"] and
                         f"{coverage['notes'] or coverage['source_url']} "
                         f"(as of {coverage['as_of']})") or "",
            "source_url": coverage["source_url"], "notes": coverage["notes"]}

    if kind == "rule_not_materialised":
        return "unknown", {
            "kind": kind,
            "reason": "a restriction is documented but its values could not be "
                      "listed, so this cannot be checked",
            "citation": f"(as of {coverage['as_of']})" if coverage else "",
            "source_url": coverage["source_url"] if coverage else None,
            "notes": coverage["notes"] if coverage else None}

    if kind == "open_list":
        return "unknown", {
            "reason": ("the source lists eligible values but does not claim to be "
                       "complete, so absence proves nothing") if eligibles else
                      ("the source describes this institution's approach but sets no "
                       "eligibility list, so there is nothing to check against"),
            "citation": f"(as of {coverage['as_of']})" if coverage else "",
            "source_url": coverage["source_url"] if coverage else None,
            "notes": coverage["notes"] if coverage else None}

    return "unknown", {
        "reason": "nothing has been researched for this institution on this point",
        "citation": "", "source_url": None,
        "notes": coverage["notes"] if coverage else None}


# ---------------------------------------------------------------------------
# Stage 2 — the soft score
# ---------------------------------------------------------------------------
def _soft_points(rules, dimension, value):
    """Score one dimension. Returns (earned, available, [explanations]).

    AGREEMENT IS COUNTED ONCE. A published preference and an observed
    pattern can say the same thing — FMO's Criteria Memorandum favours
    energy and FMO's deal record shows it. Both are shown, because a
    policy confirmed by behaviour is worth more confidence than either
    alone. But only the stronger of the two is added to the score: two
    sources agreeing is better evidence, not a bigger preference. Summing
    them would quietly favour whichever institutions happen to be
    documented twice.
    """
    soft_rules = [r for r in rules if r["rule_class"] == "soft"]
    if not soft_rules:
        return 0.0, 0.0, []

    # key -> the explanation currently counted for that key
    counted, superseded = {}, []

    def offer(key, points, explanation):
        """Keep the strongest claim per key; the rest are shown, not scored."""
        explanation["points"] = points
        previous = counted.get(key)
        if previous is not None and abs(previous["points"]) >= abs(points):
            explanation["counted"] = False
            superseded.append(explanation)
            return
        if previous is not None:
            previous["counted"] = False
            superseded.append(previous)
        explanation["counted"] = True
        counted[key] = explanation

    earned, explanations = 0.0, []
    # "Available" is the best this dimension could have scored, so a DFI
    # with many strong preferences is not flattered by simply having more
    # rules on file than another.
    available = max(r["weight"] for r in soft_rules
                    if r["disposition"] == "preferred") \
        if any(r["disposition"] == "preferred" for r in soft_rules) else 0.0

    for rule in soft_rules:
        weight = rule["weight"]
        hit = _matches(rule, value, dimension)
        key = (rule["disposition"], rule["value"])

        if dimension == "ticket" and not hit:
            # Being outside a DFI's observed range is unusual, not
            # disqualifying, and a near miss still says something.
            low = (rule["value_min"] or 0) / TICKET_STRETCH_FACTOR
            high = (rule["value_max"] or float("inf")) * TICKET_STRETCH_FACTOR
            if low <= value <= high:
                offer(key, weight * TICKET_STRETCH_CREDIT, {
                    "provenance": rule["provenance"],
                    "text": "the deal size is outside this institution's usual "
                            "range but within reach of it",
                    "citation": _cite(rule), "notes": rule["notes"]})
            else:
                offer(key, 0.0, {
                    "provenance": rule["provenance"],
                    "text": "the deal size is well outside this institution's "
                            "observed range (this is not a restriction)",
                    "citation": _cite(rule), "notes": rule["notes"]})
            continue

        if not hit:
            continue

        if rule["disposition"] == "preferred":
            offer(key, weight, {
                "provenance": rule["provenance"],
                "text": f"prefers {rule['value'] or 'this deal size'}",
                "citation": _cite(rule), "notes": rule["notes"]})
        else:  # deprioritized
            offer(key, -weight, {
                "provenance": rule["provenance"],
                "text": f"deprioritizes {rule['value']}",
                "citation": _cite(rule), "notes": rule["notes"]})

    earned = sum(e["points"] for e in counted.values())
    explanations = list(counted.values()) + superseded
    return earned, available, explanations


# ---------------------------------------------------------------------------
# Putting it together
# ---------------------------------------------------------------------------
def match(profile, conn=None, tracker=None, include_evidence=True):
    """Rank the DFIs against a profile.

    Returns {'eligible': [...], 'excluded': [...], 'errors': [...]}, each
    result carrying its own justification. Sorted best-fit first, with
    better-documented institutions breaking ties — so a DFI that scores
    well because almost nothing is known about it does not outrank one
    that scores well on evidence.
    """
    errors = validate_profile(profile)
    if errors:
        return {"eligible": [], "excluded": [], "errors": errors}

    own_conn = conn is None
    conn = conn or get_connection()
    own_tracker = tracker is None and include_evidence
    tracker = tracker or (open_tracker() if include_evidence else None)

    rules = load_rules(conn)
    coverage = load_coverage(conn)
    asked = [d for d in PROFILE_DIMENSIONS if profile.get(d)]

    eligible, excluded = [], []
    for dfi_code in DFIS:
        result = {"dfi_code": dfi_code, "name": DFIS[dfi_code]["name"],
                  "type": DFIS[dfi_code]["type"],
                  "exclusions": [], "confirmations": [], "unknowns": [],
                  "positives": [], "score": 0.0, "available": 0.0,
                  "documented": 0, "asked": len(asked), "evidence": None}

        for dimension in asked:
            value = profile[dimension]
            if dimension == "ticket":
                value = float(value)
            dfi_rules = rules.get((dfi_code, dimension), [])
            cov = coverage.get((dfi_code, dimension))

            outcome, detail = _hard_verdict(dfi_rules, cov, dimension, value)
            detail["dimension"] = dimension
            detail["value"] = value

            # "Nothing has been researched" would be untrue here: deal-size
            # evidence exists and was deliberately withheld because it does
            # not describe this institution's own cheques. Say which.
            if (dimension == "ticket" and outcome == "unknown"
                    and dfi_code in TICKET_EVIDENCE_UNRELIABLE):
                detail["reason"] = (
                    "no published ticket range, and this institution's recorded "
                    "deal sizes do not represent its own cheques, so they are "
                    "deliberately not used")
                detail["notes"] = TICKET_EVIDENCE_UNRELIABLE[dfi_code]
            if outcome == "exclude":
                result["exclusions"].append(detail)
            elif outcome == "pass":
                result["confirmations"].append(detail)
                result["documented"] += 1
            else:
                result["unknowns"].append(detail)

            earned, available, explanations = _soft_points(dfi_rules, dimension, value)
            result["score"] += earned
            result["available"] += available
            for explanation in explanations:
                explanation["dimension"] = dimension
                result["positives"].append(explanation)

            if explanations and outcome == "unknown":
                # A soft rule is still knowledge about this dimension, so it
                # counts towards how well documented the DFI is. It also means
                # "nothing has been researched" is no longer true — saying both
                # "prefers Infrastructure" and "nothing is known about sectors"
                # in the same breath is a contradiction, so the wording is
                # narrowed to what is actually missing: a GATE.
                result["documented"] += 1
                if detail.get("kind") == "rule_not_materialised":
                    # "We know this institution is restricted here but could
                    # not obtain the list" is more specific and more important
                    # than "no published rule", so it must not be overwritten
                    # just because observed deals also say something.
                    pass
                elif any(e["provenance"] == "published" for e in explanations):
                    detail["reason"] = ("no published rule decides eligibility here; "
                                        "the institution states a preference (below)")
                else:
                    detail["reason"] = ("no published rule on this point — ranked on "
                                        "observed deals only")

        if include_evidence:
            result["evidence"] = evidence_for(
                tracker, dfi_code, country=profile.get("country"),
                sector=profile.get("sector"))

        # Round before ranking. Adding 1.0 + 1.0 - 2.0 + 0.8 in binary
        # floating point gives 0.7999999999999998, which would sort BELOW an
        # institution scoring exactly 0.8 — so a place in the shortlist could
        # turn on dust at the sixteenth decimal. Rounding here also means any
        # other implementation that adds the same numbers reaches the same
        # order, which is what keeps the exported site honest.
        result["score"] = round(result["score"], 6)
        (excluded if result["exclusions"] else eligible).append(result)

    eligible.sort(key=lambda r: (-r["score"], -r["documented"], r["dfi_code"]))
    excluded.sort(key=lambda r: r["dfi_code"])

    if own_tracker and tracker:
        tracker.close()
    if own_conn:
        conn.close()
    return {"eligible": eligible, "excluded": excluded, "errors": []}


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _money(amount):
    return f"${amount / 1e6:,.1f}m" if amount else "—"


def render(results, profile):
    """Print the shortlist as readable text."""
    lines = []
    described = ", ".join(f"{d}={profile[d]}" for d in PROFILE_DIMENSIONS
                          if profile.get(d))
    lines.append(f"PROFILE: {described}")
    lines.append("=" * 78)

    if results["errors"]:
        lines.append("\nThe profile could not be used:")
        for error in results["errors"]:
            lines.append(f"  - {error}")
        return "\n".join(lines)

    lines.append(f"\nCAN AND WOULD PLAUSIBLY FINANCE THIS  "
                 f"({len(results['eligible'])} of {len(DFIS)})\n")
    for rank, r in enumerate(results["eligible"], start=1):
        confidence = (f"{r['documented']} of {r['asked']} points documented")
        lines.append(f"{rank}. {r['dfi_code']:<9} score {r['score']:+.1f}   "
                     f"({confidence})")

        for c in r["confirmations"]:
            lines.append(f"      OK       {c['dimension']}: {c['reason']}")
            lines.append(f"               source: {c['citation']}")
        for p in sorted(r["positives"], key=lambda x: -x["points"]):
            tag = "evidence" if p["provenance"] == "derived" else "policy  "
            if p.get("counted", True):
                lines.append(f"      {p['points']:+.1f} {tag} {p['dimension']}: "
                             f"{p['text']}")
            else:
                # Shown because a second source agreeing is worth knowing;
                # not added again, because agreement raises confidence, not
                # the size of the preference.
                lines.append(f"       agrees {tag} {p['dimension']}: {p['text']} "
                             f"(counted once)")
            lines.append(f"               source: {p['citation']}")
        for u in r["unknowns"]:
            lines.append(f"      ?        {u['dimension']}: {u['reason']}")

        ev = r["evidence"]
        if ev and not ev["available"]:
            lines.append(f"      !        no deal evidence available — "
                         f"the tracker holds no records for {r['dfi_code']}")
        elif ev:
            overall, ticket = ev["overall"], ev["ticket"]
            bits = [f"{overall['deals']:,} deals since {EVIDENCE_SINCE_YEAR}"]
            # Printing a median we have just declared unusable would invite
            # the reader to use it anyway.
            if r["dfi_code"] in TICKET_EVIDENCE_UNRELIABLE:
                bits.append("deal sizes not comparable (see ticket note)")
            else:
                bits.append(f"median {_money(ticket['median'])}")
            if ev["in_country"] is not None:
                bits.append(f"{ev['in_country']['deals']} in {profile['country']}")
            if ev["in_country_and_sector"] is not None:
                bits.append(f"{ev['in_country_and_sector']['deals']} in "
                            f"{profile['country']}/{profile['sector']}")
            lines.append(f"      track    {'; '.join(bits)}")
        lines.append("")

    if results["excluded"]:
        lines.append(f"\nRULED OUT ({len(results['excluded'])})\n")
        for r in results["excluded"]:
            lines.append(f"   {r['dfi_code']:<9} {r['name']}")
            for e in r["exclusions"]:
                lines.append(f"      NO       {e['dimension']}: {e['reason']}")
                if e["citation"]:
                    lines.append(f"               source: {e['citation']}")
                if e["notes"]:
                    lines.append(f"               note: {e['notes'][:150]}")
            lines.append("")

    # A structural bias, stated rather than hidden. Most of the score comes
    # from observed deals, and three of the seven DFIs have no deals in the
    # tracker at all — so they cannot earn those points no matter how well
    # they fit. Their low rank measures our visibility, not their appetite.
    blind = [r["dfi_code"] for r in results["eligible"]
             if r["evidence"] and not r["evidence"]["available"]]
    if blind:
        lines.append("-" * 78)
        lines.append(f"RANKING CAVEAT: {', '.join(blind)} have no deal records in the "
                     f"tracker, so they")
        lines.append("earn no evidence points and will rank below institutions that do.")
        lines.append("That reflects what can be seen, not how well they fit this deal.")
        lines.append("Compare them on the 'OK' lines — the documented mandate checks —")
        lines.append("rather than on score.")

    lines.append("-" * 78)
    lines.append("'?' means nothing is documented on that point — it is NOT a 'no'.")
    lines.append("'evidence' lines come from observed deals and can only ever move a")
    lines.append("DFI up or down the list; they can never rule one in or out.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="Which DFIs can and would plausibly finance this project?")
    parser.add_argument("--country")
    parser.add_argument("--sector", help=f"one of: {', '.join(SECTORS)}")
    parser.add_argument("--instrument", help=f"one of: {', '.join(INSTRUMENTS)}")
    parser.add_argument("--ticket", type=float, help="deal size in US dollars")
    parser.add_argument("--ownership", choices=OWNERSHIP_TYPES)
    parser.add_argument("--es-category", dest="es_category", choices=ES_CATEGORIES)
    args = parser.parse_args()

    profile = {d: getattr(args, d) for d in PROFILE_DIMENSIONS}
    print(render(match(profile), profile))


if __name__ == "__main__":
    main()
