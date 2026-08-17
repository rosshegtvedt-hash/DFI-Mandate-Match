"use client";

import { useEffect, useMemo, useState } from "react";

// THE ONLY CALCULATION THIS PAGE PERFORMS.
//
// Every verdict, reason, citation and score below was computed by match.py
// and baked into data.json. The page picks the pre-computed cells matching
// the chosen profile, drops any institution whose cell says "exclude", adds
// up the points and sorts. It never interprets a mandate rule.
//
// test_export.py runs this exact combination against the Python engine over
// 400 profiles; if the two ever diverge, that test fails. Please keep this
// function dumb — anything cleverer belongs in match.py.
const CATEGORICAL = ["country", "sector", "instrument", "ownership", "es_category"];

function ticketIntervalIndex(intervals, amount) {
  for (let i = 0; i < intervals.length; i++) {
    const { lo, hi } = intervals[i];
    if (lo <= amount && (hi === null || amount < hi)) return i;
  }
  return intervals.length - 1;
}

function combine(data, profile) {
  const eligible = [];
  const excluded = [];

  data.dfis.forEach((dfi, i) => {
    const cells = [];
    for (const dimension of CATEGORICAL) {
      const value = profile[dimension];
      if (value) cells.push({ dimension, cell: data.verdicts[dimension][value][i] });
    }
    if (profile.ticket) {
      const idx = ticketIntervalIndex(data.ticket.intervals, profile.ticket);
      cells.push({ dimension: "ticket", cell: data.verdicts.ticket[idx][i] });
    }

    const entry = {
      ...dfi,
      cells,
      score: Number(cells.reduce((sum, c) => sum + c.cell.e, 0).toFixed(6)),
      documented: cells.reduce((sum, c) => sum + c.cell.m, 0),
      asked: cells.length,
    };
    if (cells.some((c) => c.cell.o === "x")) excluded.push(entry);
    else eligible.push(entry);
  });

  eligible.sort(
    (a, b) =>
      b.score - a.score ||
      b.documented - a.documented ||
      a.code.localeCompare(b.code)
  );
  excluded.sort((a, b) => a.code.localeCompare(b.code));
  return { eligible, excluded };
}

const money = (v) =>
  v == null ? "—" : v >= 1e9 ? `$${(v / 1e9).toFixed(2)}bn` : `$${(v / 1e6).toFixed(1)}m`;

function Select({ label, value, options, onChange }) {
  return (
    <div className="field">
      <label>{label}</label>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">— any —</option>
        {options.map((o) => (
          <option key={o} value={o}>{o}</option>
        ))}
      </select>
    </div>
  );
}

function Lines({ entry, strings }) {
  const cells = entry.cells;
  const confirmed = cells.filter((c) => c.cell.o === "p");
  const unknown = cells.filter((c) => c.cell.o === "u");
  const scored = cells.flatMap((c) =>
    (c.cell.s || []).map((s) => ({ ...s, dimension: c.dimension }))
  );

  return (
    <>
      {confirmed.length > 0 && (
        <ul className="lines">
          {confirmed.map((c) => (
            <li key={c.dimension}>
              <span className="tag ok">yes</span>{" "}
              <b>{c.dimension}</b> — {strings[c.cell.r]}
              {c.cell.c != null && <span className="cite">{strings[c.cell.c]}</span>}
            </li>
          ))}
        </ul>
      )}

      {scored.length > 0 && (
        <ul className="lines">
          {scored
            .sort((a, b) => b.p - a.p)
            .map((s, i) => (
              <li key={i}>
                {s.k ? (
                  <span className="pts">{s.p > 0 ? "+" : ""}{s.p.toFixed(1)}</span>
                ) : (
                  <span className="pts meta">agrees</span>
                )}{" "}
                <span className="tag meta">{s.d ? "evidence" : "policy"}</span>{" "}
                <b>{s.dimension}</b> — {strings[s.t]}
                {!s.k && (
                  <em className="meta">
                    {" "}(counted once: two sources agreeing raises confidence,
                    not the size of the preference)
                  </em>
                )}
                {s.c != null && <span className="cite">{strings[s.c]}</span>}
              </li>
            ))}
        </ul>
      )}

      {unknown.length > 0 && (
        <ul className="lines">
          {unknown.map((c) => (
            <li key={c.dimension}>
              <span className="tag unk">not known</span>{" "}
              <b>{c.dimension}</b> — {strings[c.cell.r]}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export default function Page() {
  const [data, setData] = useState(null);
  const [profile, setProfile] = useState({
    country: "Kenya",
    sector: "Infrastructure",
    instrument: "Senior debt",
    ownership: "private",
    es_category: "",
    ticket: 25_000_000,
  });

  useEffect(() => {
    fetch("data.json")
      .then((r) => r.json())
      .then(setData)
      .catch(() => setData("error"));
  }, []);

  const result = useMemo(
    () => (data && data !== "error" ? combine(data, profile) : null),
    [data, profile]
  );

  if (data === "error") return <div className="shell">Could not load data.json.</div>;
  if (!data) return <div className="shell">Loading…</div>;

  const set = (key) => (value) => setProfile((p) => ({ ...p, [key]: value }));
  const { eligible, excluded } = result;
  const evidence = data.evidence;
  const blind = eligible.filter((d) => !evidence.overall[d.code]).map((d) => d.code);
  const anyField =
    CATEGORICAL.some((d) => profile[d]) || profile.ticket;

  return (
    <div className="shell">
      <h1>DFI Mandate Match</h1>
      <p className="sub">
        Which development finance institutions <b>can</b> and <b>would plausibly</b>{" "}
        finance a project — separating what their mandates permit from what their
        deal records show. Every line below carries its source and the date that
        source was read.
      </p>

      <div className="filters">
        <Select label="Country" value={profile.country}
                options={data.vocab.country} onChange={set("country")} />
        <Select label="Sector" value={profile.sector}
                options={data.vocab.sector} onChange={set("sector")} />
        <Select label="Instrument" value={profile.instrument}
                options={data.vocab.instrument} onChange={set("instrument")} />
        <Select label="Borrower type" value={profile.ownership}
                options={data.vocab.ownership} onChange={set("ownership")} />
        <Select label="E&S category" value={profile.es_category}
                options={data.vocab.es_category} onChange={set("es_category")} />
        <div className="field">
          <label>Ticket (US$ m)</label>
          <input type="number" min="0" step="5"
                 value={profile.ticket ? profile.ticket / 1e6 : ""}
                 onChange={(e) =>
                   set("ticket")(e.target.value === "" ? null
                                 : Number(e.target.value) * 1e6)} />
        </div>
      </div>

      {!anyField ? (
        <p className="note">Choose at least one field to get a shortlist.</p>
      ) : (
        <>
          <div className="counts">
            <div className="count">
              <b>{eligible.length}</b><span>not ruled out</span>
            </div>
            <div className="count">
              <b>{excluded.length}</b><span>ruled out</span>
            </div>
            <div className="count">
              <b>{data.tracker.deals.toLocaleString()}</b><span>deals behind it</span>
            </div>
          </div>

          {blind.length > 0 && (
            <p className="note">
              <b>Ranking caveat.</b> {blind.join(", ")} have no deal records in the
              tracker, so they earn no evidence points and will rank below
              institutions that do. That reflects what can be seen, not how well
              they fit. Compare them on their confirmed mandate checks rather than
              on score.
            </p>
          )}

          <h2>Can and would plausibly finance this</h2>
          {eligible.map((d, i) => {
            const ev = evidence.overall[d.code];
            const inCountry =
              profile.country && evidence.by_country[profile.country]?.[d.code];
            const inBoth =
              profile.country && profile.sector &&
              evidence.by_country_sector[`${profile.country}|${profile.sector}`]?.[d.code];
            return (
              <details className="card" key={d.code} open={i < 3}>
                <summary>
                  <span className="rank">{i + 1}</span>
                  <span className="name">{d.code}</span>
                  <span className="org">{d.name}</span>
                  <span className="score">
                    {d.score > 0 ? "+" : ""}{d.score.toFixed(1)}
                  </span>
                </summary>
                <div className="meta">
                  {d.documented} of {d.asked} points documented
                </div>
                <Lines entry={d} strings={data.strings} />
                <div className="track">
                  {ev ? (
                    <>
                      {ev.deals.toLocaleString()} deals since {data.tracker.since}
                      {ev.median != null && <> · median {money(ev.median)}</>}
                      {ev.p10 != null && (
                        <> · middle 80% {money(ev.p10)}–{money(ev.p90)}</>
                      )}
                      {inCountry ? <> · {inCountry} in {profile.country}</> : null}
                      {inBoth ? (
                        <> · {inBoth} in {profile.country} / {profile.sector}</>
                      ) : null}
                      {d.caveat && <div className="meta">⚠️ {d.caveat}</div>}
                      {d.filter && (
                        <div className="meta">
                          Evidence narrowed to <code>{d.filter}</code>.
                        </div>
                      )}
                    </>
                  ) : (
                    <>
                      No deal evidence available — the tracker holds no records for{" "}
                      {d.code}. That is a gap in the data, not zero activity.
                    </>
                  )}
                </div>
              </details>
            );
          })}

          {excluded.length > 0 && (
            <>
              <h2>Ruled out</h2>
              <p className="sub">
                Only a published rule can rule an institution out — never a
                preference, a gap in research, or an absence of past deals.
              </p>
              {excluded.map((d) => (
                <details className="card" key={d.code}>
                  <summary>
                    <span className="name">{d.code}</span>
                    <span className="org">{d.name}</span>
                  </summary>
                  <ul className="lines">
                    {d.cells
                      .filter((c) => c.cell.o === "x")
                      .map((c) => (
                        <li key={c.dimension}>
                          <span className="tag no">no</span> <b>{c.dimension}</b> —{" "}
                          {data.strings[c.cell.r]}
                          {c.cell.c != null && (
                            <span className="cite">{data.strings[c.cell.c]}</span>
                          )}
                          {c.cell.n != null && (
                            <span className="cite">{data.strings[c.cell.n]}</span>
                          )}
                        </li>
                      ))}
                  </ul>
                </details>
              ))}
            </>
          )}
        </>
      )}

      <h2>What this tool does not know</h2>
      <p className="sub">
        A missing rule means different things depending on what the source said,
        and getting that wrong is how a matching tool invents restrictions.
        <b> closed_list</b> — the source says its list is exhaustive, so a value
        not on it really is excluded. <b>open_list</b> — eligible values are
        listed but the source does not claim to be complete, so absence proves
        nothing. <b>rule_not_materialised</b> — a restriction is documented and
        cited but its values could not be obtained. <b>not_documented</b> —
        nothing has been researched; a gap in our work, never a finding about the
        institution.
      </p>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>Institution</th>
              {["country", "sector", "instrument", "ticket", "ownership",
                "es_category"].map((d) => <th key={d}>{d}</th>)}
            </tr>
          </thead>
          <tbody>
            {data.dfis.map((dfi) => (
              <tr key={dfi.code}>
                <td><b>{dfi.code}</b></td>
                {["country", "sector", "instrument", "ticket", "ownership",
                  "es_category"].map((dim) => {
                  const row = data.coverage.find(
                    (c) => c.dfi_code === dfi.code && c.dimension === dim);
                  return <td key={dim} className="meta">{row ? row.coverage : "—"}</td>;
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <footer>
        Mandate facts are hand-curated from primary sources, each with a citation
        and an as_of date; {data.rules.filter((r) => r.provenance === "published").length}{" "}
        published rules and {data.rules.filter((r) => r.provenance === "derived").length}{" "}
        derived from observed deals. Evidence comes from the DFI Deal Flow Tracker
        ({data.tracker.deals.toLocaleString()} deals, refreshed {data.tracker.as_of}),
        for deals approved {data.tracker.since} or later. Derived rules can only
        rank an institution, never rule one in or out. Compiled by RCFH Advisory.
      </footer>
    </div>
  );
}
