"""Private Streamlit app for DFI-Mandate-Match.

Run from the project folder:
    python -m streamlit run dashboard/app.py

(Use `python -m streamlit`, not plain `streamlit` — the short command isn't
on this machine's PATH.) Opens at http://localhost:8503.

The app is a thin front end over match.py. It adds no logic of its own:
every verdict, score line and citation shown here comes from the engine,
so the app and the command line can never disagree.

Three tabs, in the order you would actually use them:
    Shortlist  — the answer, with its reasoning
    Rulebook   — every mandate fact behind the answer, with sources
    Coverage   — what the tool does NOT know, stated plainly
"""

import sqlite3
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

# Let the app find config.py one folder up, regardless of where streamlit
# was launched from.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import (DB_PATH, DFIS, ES_CATEGORIES, EVIDENCE_CAVEATS,  # noqa: E402
                    EVIDENCE_ROW_FILTERS, EVIDENCE_SINCE_YEAR, INSTRUMENTS,
                    OWNERSHIP_TYPES, SECTORS, TRACKER_DB_PATH, valid_countries)
from match import PROFILE_DIMENSIONS, match, validate_profile  # noqa: E402

ANY = "— any —"

st.set_page_config(page_title="DFI Mandate Match", page_icon="🎯",
                   layout="wide", initial_sidebar_state="expanded")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
@st.cache_data
def load_reference(db_mtime: float):
    """Rulebook and coverage tables. db_mtime is only a cache key: when the
    database file changes, the cached copy is thrown away automatically."""
    conn = sqlite3.connect(DB_PATH)
    rules = pd.read_sql_query(
        "SELECT dfi_code, dimension, rule_class, disposition, value, "
        "value_min, value_max, weight, provenance, source_title, source_url, "
        "as_of, notes FROM mandate_rules", conn)
    coverage = pd.read_sql_query(
        "SELECT dfi_code, dimension, coverage, as_of, source_url, notes "
        "FROM dimension_coverage", conn)
    issues = pd.read_sql_query(
        "SELECT dfi_code, issue_type, detail, logged_at FROM quality_issues "
        "ORDER BY logged_at DESC", conn)
    conn.close()
    return rules, coverage, issues


@st.cache_data
def country_list(db_mtime: float):
    return sorted(valid_countries())


@st.cache_data
def tracker_as_of(db_mtime: float):
    conn = sqlite3.connect(TRACKER_DB_PATH.as_uri() + "?mode=ro", uri=True)
    value = conn.execute("SELECT MAX(scraped_at) FROM projects").fetchone()[0]
    deals = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    conn.close()
    return (value or "")[:10], deals


def _mtime(path):
    return path.stat().st_mtime if path.exists() else 0.0


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
def money(amount):
    """Format US dollars for Streamlit markdown.

    The backslash is not decoration: Streamlit reads a pair of dollar signs
    on one line as LaTeX math delimiters, so "median $11.3m to $147.2m"
    silently renders as an equation. Escaping every '$' keeps money looking
    like money.
    """
    if amount is None:
        return "—"
    if amount >= 1e9:
        return f"\\${amount / 1e9:,.2f}bn"
    return f"\\${amount / 1e6:,.1f}m"


def optional(label, options, key, help_text=None):
    """A select box where the first choice means 'do not filter on this'.

    Pre-filled from the URL, so a shortlist can be bookmarked or pasted to
    a colleague:  ?country=Kenya&sector=Infrastructure&ownership=sovereign
    """
    choices = [ANY] + list(options)
    from_url = st.query_params.get(key)
    index = choices.index(from_url) if from_url in choices else 0
    choice = st.sidebar.selectbox(label, choices, index=index, help=help_text)
    return None if choice == ANY else choice


# ---------------------------------------------------------------------------
# Sidebar: the project profile
# ---------------------------------------------------------------------------
st.sidebar.title("Project profile")
st.sidebar.caption("Leave a field on “any” to exclude it from the assessment "
                   "entirely — that is different from not knowing it.")

countries = country_list(_mtime(TRACKER_DB_PATH))
profile = {
    "country": optional("Country", countries, "country",
                        "Where the project is located. Matched exactly — "
                        "Dominica and the Dominican Republic are different "
                        "countries."),
    "sector": optional("Sector", SECTORS, "sector",
                       "The 14 canonical sectors shared with the deal tracker."),
    "instrument": optional("Instrument sought", INSTRUMENTS, "instrument"),
    "ownership": optional("Borrower type", OWNERSHIP_TYPES, "ownership",
                          "Usually the single most decisive field: several "
                          "bilateral DFIs cannot take sovereign exposure at all."),
    "es_category": optional("E&S category", ES_CATEGORIES, "es_category",
                            "IFC Performance Standards scale."),
}

try:
    ticket_default = float(st.query_params.get("ticket_m", 25.0))
except (TypeError, ValueError):
    ticket_default = 25.0

use_ticket = st.sidebar.checkbox("Specify a ticket size", value=True)
if use_ticket:
    millions = st.sidebar.number_input("Ticket size (US$ millions)",
                                       min_value=0.1, max_value=5000.0,
                                       value=ticket_default, step=5.0)
    profile["ticket"] = millions * 1e6
else:
    profile["ticket"] = None

# Keep the URL in step with the form so the current view can be shared.
st.query_params.update({k: str(v) for k, v in {
    "country": profile["country"], "sector": profile["sector"],
    "instrument": profile["instrument"], "ownership": profile["ownership"],
    "es_category": profile["es_category"],
    "ticket_m": millions if use_ticket else None,
}.items() if v is not None})

# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
st.title("🎯 DFI Mandate Match")
st.markdown(
    "Which development finance institutions **can** and **would plausibly** "
    "finance this project — separating what their mandates *permit* from "
    "what their deal records *show*."
)

rules_df, coverage_df, issues_df = load_reference(_mtime(DB_PATH))
as_of, tracker_deals = tracker_as_of(_mtime(TRACKER_DB_PATH))

col1, col2, col3, col4 = st.columns(4)
col1.metric("Institutions", len(DFIS))
col2.metric("Mandate facts", f"{len(rules_df[rules_df.provenance == 'published']):,}")
col3.metric("Evidence-derived", f"{len(rules_df[rules_df.provenance == 'derived']):,}")
col4.metric("Deals behind it", f"{tracker_deals:,}", help=f"Tracker refreshed {as_of}")

errors = validate_profile(profile)
tab_shortlist, tab_rules, tab_coverage = st.tabs(
    ["Shortlist", "Rulebook", "Coverage & gaps"])


# ---------------------------------------------------------------------------
# Tab 1 — the shortlist
# ---------------------------------------------------------------------------
with tab_shortlist:
    if errors:
        st.warning("Set at least one field in the sidebar to get a shortlist.")
        for error in errors:
            st.caption(f"• {error}")
    else:
        results = match(profile)
        eligible, excluded = results["eligible"], results["excluded"]

        described = " · ".join(
            f"**{d.replace('_', ' ')}**: "
            f"{money(profile[d]) if d == 'ticket' else profile[d]}"
            for d in PROFILE_DIMENSIONS if profile.get(d))
        st.markdown(f"### {len(eligible)} of {len(DFIS)} institutions are not "
                    f"ruled out")
        st.caption(described)

        blind = [r["dfi_code"] for r in eligible
                 if r["evidence"] and not r["evidence"]["available"]]
        if blind:
            st.warning(
                f"**Ranking caveat.** {', '.join(blind)} have no deal records "
                f"in the tracker, so they earn no evidence points and will "
                f"rank below institutions that do. That reflects what can be "
                f"seen, not how well they fit. Compare them on their "
                f"confirmed mandate checks rather than on score.")

        for rank, r in enumerate(eligible, start=1):
            ev = r["evidence"]
            headline = (f"**{rank}. {r['dfi_code']}** — score {r['score']:+.1f}"
                        f"  ·  {r['documented']} of {r['asked']} points documented")
            with st.expander(headline, expanded=(rank <= 3)):
                st.caption(f"{r['name']} · {r['type']}")

                if r["confirmations"]:
                    st.markdown("**Confirmed against published mandate**")
                    for c in r["confirmations"]:
                        st.markdown(f"- ✅ **{c['dimension']}** — {c['reason']}  \n"
                                    f"  <span style='color:gray;font-size:0.85em'>"
                                    f"{c['citation']}</span>",
                                    unsafe_allow_html=True)

                scored = [p for p in r["positives"] if p.get("counted", True)]
                agreeing = [p for p in r["positives"] if not p.get("counted", True)]
                if scored:
                    st.markdown("**Ranking factors**")
                    for p in sorted(scored, key=lambda x: -x["points"]):
                        tag = ("🔎 evidence" if p["provenance"] == "derived"
                               else "📜 policy")
                        st.markdown(
                            f"- `{p['points']:+.1f}` {tag} · **{p['dimension']}** — "
                            f"{p['text']}  \n"
                            f"  <span style='color:gray;font-size:0.85em'>"
                            f"{p['citation']}</span>", unsafe_allow_html=True)
                for p in agreeing:
                    st.markdown(
                        f"- `agrees` · **{p['dimension']}** — {p['text']} "
                        f"*(counted once: two sources agreeing raises "
                        f"confidence, not the size of the preference)*  \n"
                        f"  <span style='color:gray;font-size:0.85em'>"
                        f"{p['citation']}</span>", unsafe_allow_html=True)

                if r["unknowns"]:
                    st.markdown("**Not known** — these are gaps in what has been "
                                "researched, never a 'no'")
                    for u in r["unknowns"]:
                        st.markdown(f"- ❔ **{u['dimension']}** — {u['reason']}")

                st.markdown("**Track record**")
                if ev and not ev["available"]:
                    st.info(ev["reason"])
                elif ev:
                    bits = [f"{ev['overall']['deals']:,} deals since "
                            f"{EVIDENCE_SINCE_YEAR}"]
                    if ev["ticket"] and ev["ticket"]["median"]:
                        bits.append(f"median {money(ev['ticket']['median'])}")
                        bits.append(f"middle 80% {money(ev['ticket']['p10'])}–"
                                    f"{money(ev['ticket']['p90'])}")
                    if ev["in_country"] is not None:
                        bits.append(f"{ev['in_country']['deals']} in "
                                    f"{profile['country']}")
                    if ev["in_country_and_sector"] is not None:
                        bits.append(f"{ev['in_country_and_sector']['deals']} in "
                                    f"{profile['country']} / {profile['sector']}")
                    st.markdown(" · ".join(bits))
                    if r["dfi_code"] in EVIDENCE_CAVEATS:
                        st.caption("⚠️ " + EVIDENCE_CAVEATS[r["dfi_code"]])
                    if r["dfi_code"] in EVIDENCE_ROW_FILTERS:
                        st.caption("Evidence narrowed to "
                                   f"`{EVIDENCE_ROW_FILTERS[r['dfi_code']]}` — "
                                   "see Coverage & gaps.")

        if excluded:
            st.markdown("---")
            st.markdown(f"### Ruled out ({len(excluded)})")
            st.caption("Only a published rule can rule an institution out — "
                       "never a preference, a gap in research, or an absence "
                       "of past deals.")
            for r in excluded:
                with st.expander(f"**{r['dfi_code']}** — {r['name']}"):
                    for e in r["exclusions"]:
                        st.markdown(f"- 🚫 **{e['dimension']}** — {e['reason']}  \n"
                                    f"  <span style='color:gray;font-size:0.85em'>"
                                    f"{e['citation']}</span>",
                                    unsafe_allow_html=True)
                        if e.get("notes"):
                            st.caption(e["notes"])


# ---------------------------------------------------------------------------
# Tab 2 — the rulebook
# ---------------------------------------------------------------------------
with tab_rules:
    st.markdown("### Every mandate fact behind the shortlist")
    st.markdown(
        "**Hard** rules gate: they decide who is ruled out. **Soft** rules "
        "rank: they can only move a surviving institution up or down. "
        "Nothing here can be stored without a source and an `as_of` date — "
        "the database refuses it."
    )
    c1, c2, c3 = st.columns(3)
    pick_dfi = c1.multiselect("Institution", sorted(DFIS), default=[])
    pick_dim = c2.multiselect("Dimension", sorted(rules_df.dimension.unique()))
    pick_prov = c3.multiselect("Source type", ["published", "derived"])

    view = rules_df.copy()
    if pick_dfi:
        view = view[view.dfi_code.isin(pick_dfi)]
    if pick_dim:
        view = view[view.dimension.isin(pick_dim)]
    if pick_prov:
        view = view[view.provenance.isin(pick_prov)]

    st.caption(f"{len(view):,} of {len(rules_df):,} rules")
    st.dataframe(
        view.sort_values(["dfi_code", "dimension", "rule_class", "value"]),
        use_container_width=True, hide_index=True,
        column_config={
            "source_url": st.column_config.LinkColumn("source", width="small"),
            "value_min": st.column_config.NumberColumn("min US$", format="%.0f"),
            "value_max": st.column_config.NumberColumn("max US$", format="%.0f"),
            "notes": st.column_config.TextColumn("notes", width="large"),
        })


# ---------------------------------------------------------------------------
# Tab 3 — coverage and gaps
# ---------------------------------------------------------------------------
with tab_coverage:
    st.markdown("### What this tool does not know")
    st.markdown(
        "A missing rule means different things depending on what the source "
        "said, and getting that wrong is how a matching tool invents "
        "restrictions. Every institution/dimension pair is classified:"
    )
    st.markdown(
        "- **closed_list** — the source says its list is exhaustive, so a "
        "value not on it really is excluded.\n"
        "- **open_list** — the source lists eligible values but does not claim "
        "to be complete, so absence proves nothing.\n"
        "- **rule_not_materialised** — a restriction is documented and cited, "
        "but its values could not be obtained. The institution *is* "
        "restricted; we simply cannot say how.\n"
        "- **not_documented** — nothing has been researched. This is a gap in "
        "our work, never a finding about the institution."
    )

    summary = (coverage_df.groupby("coverage").size()
               .reindex(["closed_list", "open_list", "rule_not_materialised",
                         "not_documented"]).fillna(0).astype(int))
    cols = st.columns(len(summary))
    for col, (name, count) in zip(cols, summary.items()):
        col.metric(name, int(count))

    grid = coverage_df.pivot(index="dfi_code", columns="dimension",
                             values="coverage")
    st.dataframe(grid, use_container_width=True)

    st.markdown("#### Coverage detail")
    st.dataframe(coverage_df.sort_values(["dfi_code", "dimension"]),
                 use_container_width=True, hide_index=True,
                 column_config={
                     "source_url": st.column_config.LinkColumn("source"),
                     "notes": st.column_config.TextColumn("notes", width="large")})

    if EVIDENCE_ROW_FILTERS:
        st.markdown("#### Evidence narrowed on purpose")
        for dfi_code, clause in EVIDENCE_ROW_FILTERS.items():
            st.markdown(f"**{dfi_code}** — evidence restricted to `{clause}`")
        st.caption("The excluded rows are real disclosures; they answer a "
                   "different question. See EVIDENCE_ROW_FILTERS in config.py.")

    if not issues_df.empty:
        st.markdown("#### Logged data-quality issues")
        st.caption("Rows that failed validation are recorded here and NOT "
                   "loaded — nothing is ever guessed at.")
        st.dataframe(issues_df, use_container_width=True, hide_index=True,
                     column_config={"detail": st.column_config.TextColumn(
                         "detail", width="large")})

st.markdown("---")
st.caption(
    f"Mandate facts are hand-curated from primary sources, each with a "
    f"citation and an as_of date. Evidence is drawn from the DFI Deal Flow "
    f"Tracker ({tracker_deals:,} deals, refreshed {as_of}), read-only, for "
    f"deals approved {EVIDENCE_SINCE_YEAR} or later. Compiled by RCFH Advisory."
)
