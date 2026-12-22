import { useCallback, useEffect, useRef, useState } from "react";
import type { ClaimDetail, ClaimSummary, ReplaySnapshot, StreamEvent, TriageResult } from "./api";
import { getClaim, listClaims, startTriage, submitApproval } from "./api";

type Phase = "idle" | "running" | "awaiting_approval" | "done" | "error";

interface LogLine { kind: string; text: string }

const inr = (n: number) => `INR ${n.toLocaleString("en-IN")}`;

export default function App() {
  const [claims, setClaims] = useState<ClaimSummary[]>([]);
  const [selected, setSelected] = useState<ClaimDetail | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [log, setLog] = useState<LogLine[]>([]);
  const [result, setResult] = useState<TriageResult | null>(null);
  const [approval, setApproval] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const requestKey = useRef("");
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    listClaims().then(setClaims).catch((e) => setError(String(e)));
  }, []);

  const push = useCallback((kind: string, text: string) =>
    setLog((l) => [...l.slice(-200), { kind, text }]), []);

  const handleEvent = useCallback(function applyEvent(ev: StreamEvent) {
    switch (ev.event) {
      case "snapshot": {
        const snapshot = ev.data as unknown as ReplaySnapshot;
        setLog([]);
        setResult(null);
        setApproval(null);
        setError(null);
        setPhase("running");
        for (const { event, data } of snapshot.events) {
          applyEvent({ id: ev.id, event, data });
        }
        break;
      }
      case "status":
        setPhase("running");
        push("status", `${ev.data.node}: ${ev.data.message}`);
        break;
      case "evidence":
        push("evidence", `clause ${ev.data.clause_id} (${((ev.data.score as number) ?? 0).toFixed(2)})`);
        break;
      case "guard":
        push("guard", `guard: ${ev.data.code}`);
        break;
      case "decision":
        setResult(ev.data as unknown as TriageResult);
        break;
      case "approval_required":
        setApproval({ ...ev.data, cursor: ev.id });
        setPhase("awaiting_approval");
        break;
      case "done":
        setPhase("done");
        break;
      case "error":
        setError(String(ev.data.message));
        setPhase("error");
        break;
    }
  }, [push]);

  const openClaim = async (id: string) => {
    abortRef.current?.abort();
    setSelected(await getClaim(id));
    setResult(null); setApproval(null); setLog([]); setPhase("idle"); setError(null);
  };

  const runTriage = () => {
    if (!selected) return;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    setPhase("running"); setResult(null); setApproval(null); setLog([]); setError(null);
    requestKey.current = crypto.randomUUID();
    startTriage(selected.claim_id, requestKey.current, handleEvent, ac.signal)
      .catch((e) => { if (e.name !== "AbortError") { setError(String(e)); setPhase("error"); } });
  };

  const decide = (approve: boolean, override?: number | null) => {
    if (!approval || !selected) return;
    const reviewer = window.prompt("Reviewer name", "handler") ?? "handler";
    const note = approve ? (override != null ? window.prompt("Edit note (required)", "") ?? "" : "") :
      window.prompt("Rejection reason", "") ?? "";
    if (override != null && !note) { setError("An edited payout requires a note."); return; }
    setPhase("running");
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    submitApproval(approval.thread_id as string, selected.claim_id, requestKey.current,
      { approve, reviewer, proposal_version: String(approval.proposal_version),
        claim_version: String(approval.claim_version),
        note, payout_override: override ?? null }, handleEvent, ac.signal, String(approval.cursor))
      .catch((e) => { if (e.name !== "AbortError") { setError(String(e)); setPhase("error"); } });
  };

  const ageDays = (d: string) => Math.max(0, Math.floor((Date.now() - new Date(d).getTime()) / 86400000));

  return (
    <div className="layout">
      <aside className="queue">
        <h1>ClaimSense</h1>
        <p className="sub">Aster General Insurance — triage copilot</p>
        {claims.map((c) => (
          <button key={c.claim_id}
            className={`claim-row ${selected?.claim_id === c.claim_id ? "active" : ""}`}
            onClick={() => openClaim(c.claim_id)}>
            <div className="row-top">
              <strong>{c.claim_id}</strong>
              <span className="badge">{c.product}</span>
            </div>
            <div className="row-sub">{c.claim_type} · {inr(c.claimed_amount)} · {ageDays(c.incident_date)}d ago</div>
          </button>
        ))}
      </aside>

      <main className="detail">
        {!selected && <p className="muted">Select a claim from the queue.</p>}
        {selected && (
          <>
            <header>
              <h2>{selected.claim_id} <span className="badge">{selected.product} / {selected.claim_type}</span></h2>
              <p className="muted">{selected.policy_number} · incident {selected.incident_date} · reported {selected.reported_date}</p>
            </header>

            <section className="statement">
              <h3>Claimant statement (PII-redacted)</h3>
              <p>{selected.claimant_statement}</p>
              <p className="muted">docs: {selected.documents_received.join(", ") || "none"}</p>
            </section>

            <div className="actions">
              <button onClick={runTriage} disabled={phase === "running"}>
                {phase === "running" ? "Triaging…" : "Start triage"}
              </button>
              {phase === "running" && (
                <button className="ghost" onClick={() => abortRef.current?.abort()}>Stop</button>
              )}
            </div>

            {(log.length > 0 || result) && (
              <section className="stream">
                {log.map((l, i) => (
                  <div key={i} className={`log ${l.kind}`}>{l.text}</div>
                ))}
              </section>
            )}

            {result && (
              <section className={`result ${result.decision.toLowerCase()}`}>
                <h3>Recommendation: {result.decision}</h3>
                {result.decision === "COVERED" && <p><strong>Payout:</strong> {inr(result.payout_amount)}</p>}
                {result.missing_documents.length > 0 &&
                  <p><strong>Missing documents:</strong> {result.missing_documents.join(", ")}</p>}
                {result.fraud_indicators.length > 0 &&
                  <p><strong>Fraud indicators:</strong> {result.fraud_indicators.join(", ")}</p>}
                <p><strong>Primary clause:</strong> {result.primary_clause}</p>
                <p className="muted">cited: {result.cited_clauses.join(", ")}</p>
                <p>{result.rationale}</p>
                <p className="muted">{result.status} · {result.latency_ms}ms · thread {result.thread_id}</p>
              </section>
            )}

            {phase === "awaiting_approval" && approval && (
              <section className="approval">
                <h3>Approval required</h3>
                <pre>{JSON.stringify((approval.payload as Record<string, unknown>) ?? approval, null, 2)}</pre>
                <div className="actions">
                  <button onClick={() => decide(true)}>Approve</button>
                  <button className="ghost" onClick={() => {
                    const amt = window.prompt("Payout override (INR)", String(result?.payout_amount ?? 0));
                    if (amt != null) decide(true, parseInt(amt, 10));
                  }}>Approve with edit</button>
                  <button className="danger" onClick={() => decide(false)}>Reject</button>
                </div>
              </section>
            )}

            {error && <p className="error">{error}</p>}
          </>
        )}
      </main>
    </div>
  );
}
