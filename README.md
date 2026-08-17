# DFI-Mandate-Match

Takes a project profile — country, sector, instrument, ticket size,
sovereign/private, E&S category — and returns a ranked, justified
shortlist of which DFIs *can* and *would plausibly* finance it.

Institutions in scope: **IFC, DFC, BII, Proparco, FMO, EBRD, AfDB**.

## The two ideas this is built on

**1. Hard constraints are separate from soft preferences.**
A *hard* rule is a gate: the DFI either can do the deal or is ruled out
(FMO cannot take sovereign exposure; EBRD only operates in its countries
of operation). A *soft* rule is a ranking nudge: it never rules anyone
out, it just moves a surviving DFI up or down (a DFI that prefers
climate deals, or that rarely writes cheques under $10m). Mixing the two
is what makes naive matching tools useless, so the database physically
refuses to store a rule that has not declared which one it is.

**2. Your deal tracker is the evidence layer.**
Stated mandate says what a DFI *can* do. The
[DFI Deal Flow Tracker](../DFI%20Deal%20Tracker) — 34,639 real
disclosures — shows what it *actually does*. A shortlist entry is
justified by both.

## Non-negotiable rules

- **Never fabricate a mandate rule or a match reason.** Every mandate
  fact carries a `source_url` and an `as_of` date, enforced by the
  database, not by good intentions.
- **If data is missing, say so.** "No evidence available" and "no deals
  found" are different claims and are never collapsed into each other.

## Status

| # | Component | State |
|---|-----------|-------|
| 1 | `config.py`, `database.py` — schema and guard rails | **done** |
| 2 | `mandate_rules.csv`, `load_mandates.py` — the curated facts | **done (partial coverage)** |
| 3 | `evidence.py` — revealed preference from the tracker | **done** |
| 4 | `match.py` — hard filter, then soft score | **done** |
| 5 | `dashboard/app.py` — Streamlit app | **done** |
| 6 | `export_web_data.py`, `web/` — Next.js static site for Vercel | **done** |

### Mandate coverage so far

891 rules loaded from primary sources. **21 of 42 (DFI × dimension) pairs
are documented; 21 are not.** The gaps are gaps in *research*, not
findings about the DFIs — the matcher must report them as unknown, never
as "no".

| DFI | Documented | Source |
|---|---|---|
| **DFC** | 188 countries, 5 instruments | Where we work (P.L. 119-60); Our Products |
| **FMO** | 130 countries, 3 sectors, 3 instruments, sovereign exclusion | Criteria Memorandum §§5–7; Annual Report 2025 |
| **BII** | 95 countries, 14 sectors, 5 instruments | Investment Policy 2026–31 (Appendix 2, B1.1, B3.1) |
| **AfDB** | 54 countries | 54 regional member countries, as of 2024-12-31 |
| **EBRD** | 43 countries, sovereign preference | Countries of operations; Agreement Art. 11.3(i) |
| **Proparco** | 141 countries, 6 sectors, 4 instruments, sovereign exclusion | OECD DAC List; AFD Group URD 2021 §1.5.3.1 |
| **IFC** | 185 member countries, 7 sectors, sovereign exclusion | WBG membership list; Sectors and Expertise; Articles Art. III §3(i) |

Every institution now has its country scope documented, and six of the
seven have ownership settled. The remaining gaps are **sector rules for
AfDB, DFC and EBRD**, **instrument rules for AfDB and EBRD**, and
**ticket sizes** — no DFI publishes a citable minimum or maximum, so the
tracker's deal evidence is the answer there rather than a gap to fill.
E&S is evidence-only by design (no institution bars a risk category), so
its "undocumented" row is expected rather than outstanding.

**IFC's country scope is membership, and it is loaded as an OPEN list on
purpose.** IFC may only invest in its member countries, so membership is a
genuine gate — but the recovered list has 185 names against the 186 the
source states, and one could not be identified. An incomplete *closed*
list would wrongly exclude a real member, which is the worst error this
tool can make, so absence is reported as unknown instead. The cost is that
a non-member (Taiwan, say) is reported as unknown rather than excluded.
Verify the full 186 and the coverage can be flipped to `closed_list`.
Note too that IFC's membership includes high-income countries such as the
United States and Japan; the Articles' "particularly in the less developed
areas" is a preference, visible in the evidence layer, not a rule.

**IFC's sector rules are soft.** Its "Sectors and Expertise" page states
where IFC has expertise, not what it may finance, and mixes industries
with themes and products (Blended Finance, Corporate Governance,
Mobilizing Private Capital). Only the seven genuine industries are mapped.
IFC's real sector-side constraint is its **Exclusion List** — weapons,
tobacco, gambling, unbonded asbestos, drift nets and others — which bars
specific *activities*, far below the resolution of the 14 canonical
sectors. Barring weapons is not barring Manufacturing, so it is **not
modelled**, and the matcher does not imply it has been checked.

Facts deliberately **not** loaded, because they could not be confirmed on
the institution's own site: FMO's widely-quoted USD 7.5–40m ticket range,
Proparco's EUR 3–100m loan range, and DFC's USD 1bn product ceilings.

Three source-driven distinctions worth knowing:

- **IFC's sovereign restriction is a HARD exclusion** (the Articles bar a
  government guarantee of repayment outright), but **EBRD's is a SOFT
  deprioritization** — Article 11.3(i) caps *state-sector* operations at
  40% of the portfolio, which is a ceiling to compete against, not a ban.
  A tool that treated both as "no sovereign" would be wrong about EBRD.
- **BII's country list is closed but its instrument list is open.** The
  policy says capital "will only be invested in" the Appendix 2
  countries, so an unlisted country is genuinely excluded. It also says
  BII "may utilise any instrument… including (without limitation)", so an
  unlisted instrument is *unknown*, not banned. The
  `dimension_coverage` table records which kind each list is.
- **A rule you can cite but cannot enumerate is a third thing.** Proparco's
  scope is *"all developing countries as defined by the OECD DAC"* — real and
  cited, but for a long time unenumerable here because oecd.org blocks
  automated access. That is not "no rule": Proparco *is* restricted, we just
  could not say to what. It was stored as `rule_not_materialised` so the
  matcher passed Proparco through **with a warning** rather than either
  silently excluding it or silently treating it as unrestricted.
  **It is now resolved** — the DAC list was retrieved from `webfs.oecd.org`,
  which is not behind the same challenge, and all 141 entries are loaded. No
  institution needs the state today, but it remains in the schema and under
  test, because the next cited-but-unenumerable rule will.

Two places where a faithful reading meant *weakening* a rule:

- **FMO's and Proparco's sector focus is stored as a SOFT preference**, not
  a gate. Both describe a *strategy* ("including, but not limited to…";
  "sector-focused strategy"), not a prohibition. Reading either as hard
  would wrongly exclude them from every deal outside three sectors.
- **FMO's country list is marked `open_list` even though it was
  materialised from a rule.** FMO's Criteria Memorandum §5 defines
  eligibility as any World Bank low-, lower-middle- or upper-middle-income
  classification *in any of the past four years*. The loaded list uses the
  **current** classification, which is narrower — a country that graduated
  to high income in the last four years is still FMO-eligible but is
  missing here. Marking the list open means that absence reads as
  *unknown* rather than *excluded*, so the approximation can never produce
  a false rejection.

## The evidence layer

`evidence.py` opens the deal tracker **read-only** and answers one
question: what has each DFI actually financed since **2016**? (The tracker
goes back to 1960, but a 1991 EBRD commitment says nothing about today's
appetite. The window is `EVIDENCE_SINCE_YEAR` in `config.py`.)

All seven institutions now have tracker records (BII, FMO and Proparco
loaders were added to the tracker in August 2026):

| DFI | deals | countries | sectors | instruments | E&S | median ticket |
|---|---|---|---|---|---|---|
| EBRD | 4,147 | 39 | 8 | 3 | 0 | $10.3m |
| IFC | 2,596 | 119 | 10 | 3 | 6 | $40.7m |
| AfDB | 1,949 | 54 | 8 | 0 | 0 | $11.3m |
| BII | 1,080 | 47 | 11 | 0 | 0 | $15.0m |
| DFC | 927 | 93 | 13 | 5 | 3 | $12.0m |
| FMO | 825 | 77 | 3 | 0 | 0 | $15.0m |
| Proparco | 824 | 89 | 10 | 4 | 3 | $14.6m |

A **`0`** means the DFI has deals but none carries a value this project can
read — AfDB, BII and FMO publish no instrument; EBRD publishes no E&S
category. A **`—`** would mean the tracker holds no records at all for
that institution, which is a gap in the data and never zero activity; no
institution is in that state today, but the distinction is still enforced
in code and tested with a synthetic institution, so the next loader-less
DFI is protected.

### Two deal-size problems, fixed at source

Ticket size is the one thing no DFI publishes, so it comes entirely from
observed deals — which makes it the easiest number to get badly wrong.
Two institutions were briefly suppressed here (`TICKET_EVIDENCE_UNRELIABLE`
in `config.py`, now empty) until their tracker loaders were corrected:

- **BII** — IATI amounts were lifetime commitment totals that stated
  facility envelopes rather than BII's participation ("Africa Gateway" at
  $1,625m). Observed 2016+ volume was $59.9bn against a portfolio of
  roughly $10bn. Now $400m and $26.7bn, consistent with £1.8bn of gross
  new commitments a year.
- **FMO** — the loader was reading FMO's IATI feed, which publishes only
  the funds FMO manages for the Dutch state, so the median "deal" was
  $0.3m of MASSIF grant disbursement. Now sourced from FMO's own project
  data with the fund recorded per row.

The mechanism stays in place because the next loader will need it.

### FMO's evidence is narrowed on purpose

FMO's tracker rows cover both its own balance sheet and the public funds
it manages for the Dutch government. Those funds have their own mandates
and much smaller cheques, so `EVIDENCE_ROW_FILTERS` restricts FMO's
evidence to `description = 'Fund: FMO'` — 825 of 1,386 rows since 2016.
Blending them halves FMO's apparent deal size ($8.9m vs $15.0m) and tilts
its sector mix towards financial inclusion. The excluded rows are real
disclosures and are reported as excluded, not silently dropped; delete the
entry to include them.

For the other five, ticket evidence is real signal: IFC's median deal is
four times EBRD's.

### Derived rules

262 soft rules are generated from observed deals (237 country, 15 sector,
6 instrument, 4 ticket). They are tagged `provenance='derived'` and **the
database physically prevents them from being hard gates** — what a DFI
has not done is not evidence that it cannot. A DFI may simply never have
been asked.

Two crosswalks translate each institution's own vocabulary into this
project's, in the same editable-CSV style as the tracker's
`sector_mapping.csv`:

- **`instrument_mapping.csv`** — e.g. DFC "Direct Lending" and IFC "Loan"
  both become *Senior debt*; EBRD "Debt + Equity" counts as evidence for
  **both** senior debt and equity.
- **`es_category_mapping.csv`** — deliberately **incomplete**. AfDB's
  "Category 1/2/3/4" and DFC's "FI A/Fund A" almost certainly correspond to
  the IFC A/B/C and FI-1/2/3 scale, but no source establishing the
  equivalence has been loaded, so those cells are blank with a note saying
  exactly what to type if you can cite one. A blank canonical column means
  *deliberately unmapped*, and unmapped values are reported, never silently
  dropped.

Co-financed deals are **not** deduplicated here. If IFC and EBRD both
financed one project, each really did do a deal — deduplication matters
when totalling the market, not when describing one institution's activity.

## The matcher

`match.py` runs two stages that are deliberately kept apart.

**Stage 1 — the hard filter.** A DFI is ruled out only when a *published*
rule says so: an explicit exclusion, or a value missing from a list its own
source calls exhaustive. Nothing else can exclude anyone. Specifically,
none of these ever excludes a DFI:

| | why not |
|---|---|
| a soft preference | it ranks, it does not gate |
| a value missing from an **open** list | the source never claimed to be complete |
| a rule we could not enumerate | Proparco is restricted, we just cannot say how |
| a dimension nobody researched | ignorance is not a finding |
| having done no deals there | a DFI may simply never have been asked |

**Stage 2 — the soft score.** Reorders the survivors only. Published
preferences and evidence-derived patterns both contribute, each line
labelled `policy` or `evidence` and carrying its source and as_of date.

The worked example, on a sovereign deal:

```
EBRD    -2.0 policy   ownership: deprioritizes sovereign
                      source: Agreement Establishing the EBRD, Article 11.3(i)
IFC     NO   ownership: sovereign is explicitly excluded
                      source: IFC Articles of Agreement, Article III, Section 3(i)
```

Same question, two different answers, because the underlying instruments
say different things. That distinction is the reason the project exists.

### Three things to know about the ranking

- **Agreement is counted once.** A published preference and an observed
  pattern can say the same thing — Proparco's URD says it favours
  infrastructure and its deal record shows it. Both lines are printed, one
  marked `agrees … (counted once)`, but only the stronger is scored. Two
  sources agreeing raises confidence, not the size of the preference;
  summing them would quietly favour whichever institutions happen to be
  documented twice.
- **Ticket size is evidence-only.** A deal outside a DFI's observed range
  scores zero on that dimension — never a negative — because no DFI
  publishes a ticket limit. A deal within 3× of the range gets partial
  credit. For FMO and BII the dimension is reported as unknown entirely.
- **The RANKING CAVEAT is conditional.** While every institution has
  tracker evidence it does not appear. If a DFI is ever added to scope
  before its loader exists, it returns automatically and names the
  affected institutions — because otherwise a DFI would rank low purely
  for being invisible, not for fitting badly.

## The public site

`export_web_data.py` writes `web/public/data.json`; the Next.js app in
`/web` is a static site, so there is no server or database to host.

**The matching logic is not ported to JavaScript.** A second
implementation would drift from the first, and the whole point of this
project is that every verdict traces to one rulebook. Instead the browser
is given *answers*: because the engine judges each dimension
independently, the export bakes one verdict per (institution × dimension ×
value) — 1,911 cells — and the page only picks the cells matching the
profile, drops any institution whose cell says "exclude", sums the points
and sorts. No mandate reasoning happens in the browser.

Ticket size, the one continuous dimension, is exported as 29 intervals
whose boundaries are derived from the stored rules themselves, so
behaviour really is constant inside each one — the intervals are exact,
not a bucketing approximation. The two kinds of bound are not symmetric
(a minimum is inclusive at the bound, a maximum is inclusive *up to* it),
which is why the boundaries use `math.nextafter`.

`test_export.py` is what makes this safe: it re-implements the page's
combination in Python and checks it against the engine over 400 profiles —
including tickets landing exactly on interval boundaries — comparing
exclusions, scores, rankings and documented counts. **If anyone ever adds
real logic to the page, that test starts failing.**

```
python export_web_data.py        # refresh web/public/data.json from the DB
cd web
npm run dev                      # local preview at http://localhost:3002
```

**Refreshing the live site** after a data update: run the pipeline, run
`python export_web_data.py`, then commit and push — Vercel redeploys
automatically. The payload is ~0.72 MB; repeated citations are interned
into a string table, which is the difference between that and about 6 MB.

## Environmental & social risk levels

The institutions **do not share a scale**, so this project uses neutral
risk levels rather than any one institution's letters:

| | direct levels | financial intermediary |
|---|---|---|
| **This project** | High · Substantial · Moderate · Low | FI high · FI moderate · FI low |
| IFC | A · B · C | FI-1 · FI-2 · FI-3 |
| DFC | A · B · C | FI-A · FI-B · FI-C |
| Proparco (AFD) | **A · B+ · B · C** | IF-A · IF-B · IF-C |
| AfDB | 1 · 2 · 3 | 4 (FI-A/B/C) |

AFD classifies into *"High risks (A), Substantial risks (B+), Moderate
risks (B) or Low risks (C)"* — four direct levels. That "Substantial" step
exists nowhere else here, so a three-level vocabulary would have forced 122
Proparco deals into either High or Moderate on no authority at all.

Each institution's categories are mapped using **that institution's own
published definition of the risk involved** — DFC's ESPP 2024 says Category
A is "considered high risk", so it maps to High. No cross-institution
equivalence is asserted: the claim is not that AfDB Category 1 *is* IFC
Category A, only that each describes its own top class as significant
adverse impact.

**AfDB is now mapped too.** Its ESAP could not be fetched — every
`afdb.org` path returns HTTP 403 — but opening the URL in a browser
downloaded it, and the definitions were read from the file directly:
Category 1 *"likely to induce significant, irreversible adverse
environmental and / or social impacts"* → High; Category 2 *"less
adverse… detrimental site-specific"* → Moderate; Category 3 *"negligible
adverse… do not require an environmental and social assessment"* → Low.
That covers **1,577 of AfDB's categorised deals**.

Still unmapped, each for a stated reason: **AfDB's Category 4 and
FI-A/B/C** (the 2015 ESAP sub-classifies FI operations as 4(1)/4(2)/4(3),
not FI-A/B/C — those labels come from a later scheme that could not be
read), **DFC's "Category D"** (its ESPP 2024 has no Category D at all;
those 102 rows predate it, from the OPIC era), and **Proparco's
IF-A/B/C** (reading "IF" as *intermédiaire financier* is inference, not a
source).

**E&S is evidence-only, by design.** No institution here publishes a rule
barring a risk category — they all finance the top level, with more
process. So E&S can never gate; it only answers "has this institution
actually done deals at this risk level?"

Unusually, the share floor that governs other derived rules is **not**
applied to E&S (`MIN_SHARE_FOR_ES_RULE = 0`). With only ~6 levels, a
below-average share does not mean "does not do these": IFC has closed 121
high-risk deals since 2016 — more than Proparco's 75 — but at 4.7% of its
book against Proparco's 24.6%. A 10% floor would have reported that IFC
does no high-risk business at all. Both now appear, weighted by share.

## Ownership: four different answers to one question

Borrower type does more filtering than any other dimension, and the seven
institutions land in four genuinely different places. Asked about a
**sovereign** borrower:

| | outcome | why |
|---|---|---|
| **AfDB** | ✅ eligible | Charter Art. 14 names "any regional member" |
| **EBRD** | ranked down −2.0 | Agreement Art. 11.3(i) caps state-sector at 40% of portfolio |
| **DFC**, **BII** | passes, flagged unknown | neither governing document imposes an ownership bar |
| **IFC**, **FMO**, **Proparco** | 🚫 excluded | each is barred from sovereign exposure by its own document |

Two of these cut against the obvious assumption, which is why they were
worth reading rather than guessing:

- **DFC is not barred from sovereign exposure.** 22 U.S.C. 9621 authorises
  insurance and reinsurance for "private sector entities *and qualifying
  sovereign entities*", and DFC inherited USAID's sovereign loan guarantee
  authority. Treating DFC like IFC or FMO would have invented a
  restriction the statute does not impose.
- **BII's Investment Policy sets no ownership rule at all.** The full text
  contains no occurrence of "sovereign", "state-owned" or "publicly
  owned". That is a *finding about the governing document*, recorded as
  such — not an unresearched gap. If BII has an ownership rule it lives
  somewhere other than its Investment Policy.

**AfDB is the only institution whose charter explicitly covers all three
borrower types** — "any regional member, political subdivision or any
agency thereof or for any institution or undertaking in the territory of
any regional member" — which is why it runs both sovereign and
non-sovereign windows. Its ownership list is `closed_list`, so it is never
excluded on this dimension; that is the correct answer, not a loophole.

Source note: the AfDB Agreement is cited from the **UN Treaty Series**
(vol. 1276, I-21052) rather than afdb.org, because every afdb.org path
returns HTTP 403 to automated access.

### Known data gaps

- **FMO's and BII's recorded deal sizes are unusable** — see the evidence
  section above. FMO's whole tracker population is Dutch-government
  programme funds rather than its own book.
- **AfDB** tracker rows come from MapAfrica and cover the whole bank,
  including sovereign operations — not just its private-sector window.
- **Proparco's** tracker rows cover only projects signed from 2014 onwards
  *and* only those where the client authorised disclosure, so Proparco
  counts and totals are a floor, never a complete picture, and are not
  comparable like-for-like with IFC/EBRD/AfDB volumes.
- **Instrument** is NULL for all of AfDB, BII and FMO, so instrument
  evidence covers only IFC, DFC, EBRD and Proparco.
- **E&S category** is mapped for IFC, DFC and Proparco but not AfDB — see
  above.
- **Exclusion lists are finer-grained than the 14 canonical sectors.** FMO
  and IFC both publish activity-level exclusions (weapons, forced labour,
  unbonded asbestos, fossil fuels). None of these maps onto a canonical
  sector — excluding "weapons" is not excluding "Manufacturing" — so they
  are **not modelled**, and the matcher must not imply it has checked them.
  Modelling them properly needs an `activity` dimension.

## Running it

Open a terminal in this folder (in File Explorer: right-click an empty
spot → "Open in Terminal").

```
python database.py       # 1. create the database and seed the DFI roster
python load_mandates.py  # 2. load the curated CSVs (wipes and reloads)
python evidence.py       # 3. rebuild the derived rules from the deal tracker
python export_web_data.py # 4. refresh web/public/data.json for the public site
python test_schema.py    # 5. prove the database guard rails still work
python test_loader.py    # 6. prove the loader still refuses bad rows
python test_evidence.py  # 7. prove the evidence layer tells the truth
python test_match.py     # 8. prove only published hard rules can exclude
python test_export.py    # 9. prove the export reproduces the engine exactly
```

To actually ask it something, either from the terminal:

```
python match.py --country Kenya --sector Infrastructure --instrument "Senior debt" --ticket 25000000 --ownership private
```

...or in the app:

```
python -m streamlit run dashboard/app.py
```

(Use `python -m streamlit`, not plain `streamlit` — the short command isn't
on this machine's PATH.) Opens at <http://localhost:8503>, alongside the
deal tracker on 8501 and the fiscal-space dashboard on 8502. Keep the
terminal window open while using it; stop with Ctrl+C.

## The app

Three tabs, in the order you would actually use them.

**Shortlist** — the answer. Set the project profile in the sidebar; each
institution expands to show what was confirmed against its published
mandate (✅), what moved it up or down and why (`📜 policy` versus
`🔎 evidence`, every line with its source and as_of date), what is not
known (❔), and its track record. Ruled-out institutions are listed
separately with the rule that excluded them.

**Rulebook** — all 974 rules behind the answer, filterable by institution,
dimension and source type, each with a clickable source link.

**Coverage & gaps** — what the tool does *not* know, as a grid of every
institution × dimension pair classified `closed_list` / `open_list` /
`rule_not_materialised` / `not_documented`, plus any evidence narrowing
and the logged data-quality issues.

The app holds no logic of its own — it calls the same `match.py` the
command line does, so the two can never disagree.

**Shareable views:** the sidebar is mirrored into the URL, so any shortlist
can be bookmarked or pasted to a colleague:

```
http://localhost:8503/?country=Kenya&sector=Infrastructure&ownership=sovereign&ticket_m=25.0
```

**Step 3 must come after step 2, every time.** `load_mandates.py` replaces
the whole `mandate_rules` table, which deletes the rules `evidence.py`
derived from the deal tracker; `evidence.py` puts them back. It is the
same ordering idea as `harmonize.py` / `dedupe.py` in the tracker, and
`load_mandates.py` prints a reminder. `evidence.py` only ever touches the
rows it owns (`provenance = 'derived'`) and never disturbs curated ones.

All six are safe to re-run. `test_schema.py` runs inside a transaction it
throws away, so it never leaves test data behind.

### Editing the mandate facts

`mandate_rules.csv` and `dimension_coverage.csv` are the source of truth.
Open either in Excel (keep them saved as CSV), edit, then re-run
`python load_mandates.py`.

A row that fails validation is **rejected and logged to the
`quality_issues` table, never loaded and never guessed at**. The loader
checks every value against the vocabularies in `config.py` and will tell
you which line was wrong and why — including a "did you mean…?" hint for
a near-miss spelling, which it will never silently apply for you.

## How the mandate rules are stored

One table, `mandate_rules`, one row per fact. Read a row as a sentence:

| dfi_code | disposition | value | dimension | rule_class |
|---|---|---|---|---|
| FMO | excluded | sovereign | ownership | hard |
| BII | preferred | Kenya | country | soft (weight 2.0) |

`ticket` is the one numeric dimension — those rows use `value_min` /
`value_max` in US dollars instead of `value`, with NULL meaning
"open-ended in that direction".

The controlled vocabularies (14 sectors, the country list, instruments,
ownership types, E&S categories) live in `config.py` and are **copied
from the tracker's harmonized fields**, so both projects speak the same
language. Country names are matched exactly, never fuzzily — `Dominica`
and `Dominican Republic` are different countries, and fuzzy matching has
already produced one wrong headline in this family of projects.
