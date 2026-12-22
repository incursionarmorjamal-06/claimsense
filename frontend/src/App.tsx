import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { ClaimDetail, ClaimSummary, ReplaySnapshot, StreamEvent, TriageResult } from "./api";
import {
  ApiError, cancelRun, clearSession, getClaim, getPayoutStatus, getStoredReviewer, getStoredToken,
  login as apiLogin, listClaims, startTriage, streamClaimEvents, submitApproval,
} from "./api";

type Phase = "loading" | "idle" | "running" | "cancelling" | "awaiting_approval" | "submitting" | "done" | "error";

interface LogLine { kind: string; text: string }

interface ApprovalState {
  threadId: string;
  runId: string | null;
  claimVersion: number | null;
  proposalVersion: number | null;
}

interface RunRef {
  claimId: string;
  threadId: string | null;
  runId: string | null;
  cursor: string;
  cancellation: { response?: Promise<void> } | null;
  paused?: boolean;
}

const inr = (n: number) => `INR ${n.toLocaleString("en-IN")}`;

const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

function usageLine(r: { tokens?: number | null; cost_usd?: number | null; usage_status?: string }): string {
  if (r.usage_status === "unknown" || (r.tokens == null && r.cost_usd == null)) {
    return "Usage: unavailable";
  }
  const parts: string[] = [];
  if (r.tokens != null) parts.push(`${r.tokens.toLocaleString()} tokens`);
  if (r.cost_usd != null) parts.push(`$${r.cost_usd.toFixed(4)}`);
  return `Usage: ${parts.join(" · ") || "unavailable"}${r.usage_status ? ` (${r.usage_status})` : ""}`;
}

export default function App() {
  const [claims, setClaims] = useState<ClaimSummary[]>([]);
  const [selected, setSelected] = useState<ClaimDetail | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [log, setLog] = useState<LogLine[]>([]);
  const [result, setResult] = useState<TriageResult | null>(null);
  const [approval, setApproval] = useState<ApprovalState | null>(null);
  const [deliveryState, setDeliveryState] = useState<string | null>(null);
  const [payoutReceipt, setPayoutReceipt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [editAmount, setEditAmount] = useState("");
  const [announcement, setAnnouncement] = useState("");
  const [reviewerId, setReviewerId] = useState<string | null>(getStoredReviewer());
  const [loginId, setLoginId] = useState("");
  const [password, setPassword] = useState("");

  const abortRef = useRef<AbortController | null>(null);
  const runRef = useRef<RunRef>({ claimId: "", threadId: null, runId: null, cursor: "", cancellation: null });
  const genRef = useRef(0);
  const selectedIdRef = useRef<string | null>(null);
  const triageLock = useRef(false);
  const submitLock = useRef(false);

  useEffect(() => {
    if (reviewerId && getStoredToken()) {
      listClaims(reviewerId).then(setClaims).catch((e) => setError(String(e)));
    }
  }, [reviewerId]);

  const payoutActionId = result?.action_id;
  const payoutClaimId = result?.claim_id;
  useEffect(() => {
    setPayoutReceipt(null);
    if (!payoutActionId || !payoutClaimId || !reviewerId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const payout = await getPayoutStatus(
          payoutClaimId, payoutActionId, reviewerId, controller.signal,
        );
        if (controller.signal.aborted) return;
        setDeliveryState(payout.delivery_state);
        setPayoutReceipt(payout.receipt);
        if (payout.delivery_state === "SUCCEEDED" || payout.delivery_state === "FAILED") return;
      } catch (error) {
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) return;
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 2000);
    };
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [payoutActionId, payoutClaimId, reviewerId]);

  const push = useCallback((kind: string, text: string) =>
    setLog((l) => [...l.slice(-300), { kind, text }]), []);

  const announce = useCallback((text: string) => setAnnouncement(text), []);

  const resetRun = useCallback(() => {
    setResult(null);
    setApproval(null);
    setDeliveryState(null);
    setLog([]);
    setNote("");
    setEditAmount("");
  }, []);

  const sendQueuedCancellation = useCallback((run: RunRef) => {
    const cancellation = run.cancellation;
    if (!cancellation || cancellation.response || !run.runId) return;
    cancellation.response = cancelRun(run.runId, reviewerId ?? "", crypto.randomUUID()).catch((e) => {
      if (run !== runRef.current || run.cancellation !== cancellation) return;
      run.cancellation = null;
      setError(`Cancel request failed: ${String(e)}`);
      setPhase((current) => current === "cancelling"
        ? (run.paused ? "awaiting_approval" : "running")
        : current);
      announce("Cancel request failed.");
    });
  }, [announce]);

  /** Apply one SSE event. Frames from a previously selected claim are dropped. */
  const handleEvent = useCallback(function applyEvent(ev: StreamEvent) {
    const data = ev.data;
    const claimId = typeof data.claim_id === "string" ? data.claim_id : null;
    if (claimId && claimId !== selectedIdRef.current) return;
    const threadId = typeof data.thread_id === "string" ? data.thread_id : null;
    const run = runRef.current;
    if (threadId && run.claimId === selectedIdRef.current && !run.threadId) {
      run.threadId = threadId;
    }
    if (threadId && run.claimId === selectedIdRef.current && run.threadId &&
        threadId !== run.threadId) return;
    if (typeof data.run_id === "string" && run.claimId === selectedIdRef.current) {
      run.runId = data.run_id;
      sendQueuedCancellation(run);
    }
    if (ev.id) run.cursor = ev.id; // freshest applied cursor for reconnects

    switch (ev.event) {
      case "status":
        push("status", `${data.node ?? ""}: ${data.message ?? ""}`.trim());
        break;
      case "evidence":
        push("evidence", `clause ${data.clause_id ?? "?"}`);
        break;
      case "guard":
        push("guard", `guard: ${data.code ?? JSON.stringify(data)}`);
        break;
      case "decision":
        setResult(data as unknown as TriageResult);
        break;
      case "approval_required":
        run.paused = true;
        setApproval({
          threadId: String(data.thread_id ?? ""),
          runId: typeof data.run_id === "string" ? data.run_id : null,
          claimVersion: num(data.claim_version),
          proposalVersion: num(data.proposal_version),
        });
        if (typeof data.run_id === "string") runRef.current.runId = data.run_id;
        setPhase(run.cancellation ? "cancelling" : "awaiting_approval");
        if (!run.cancellation) announce("Proposal ready. Approval required.");
        break;
      case "snapshot": {
        // Authorized state replacement from the read route.
        const snap = data as Record<string, unknown>;
        if (Array.isArray(snap.events)) {
          const history = snap as unknown as ReplaySnapshot;
          setLog([]);
          setResult(null);
          setApproval(null);
          setDeliveryState(null);
          setError(null);
          setPhase("running");
          for (const entry of history.events) {
            applyEvent({
              id: `${history.thread_id}.${entry.seq}`,
              event: entry.event,
              data: entry.data,
            });
          }
          break;
        }
        setResult(snap.result ? snap.result as unknown as TriageResult : null);
        if (snap.approval && typeof snap.approval === "object") {
          const a = snap.approval as Record<string, unknown>;
          setApproval({
            threadId: String(a.thread_id ?? ""),
            runId: typeof a.run_id === "string" ? a.run_id : null,
            claimVersion: num(a.claim_version),
            proposalVersion: num(a.proposal_version),
          });
        } else {
          setApproval(null);
        }
        setDeliveryState(typeof snap.delivery_state === "string" ? snap.delivery_state : null);
        const phaseName = typeof snap.phase === "string" ? snap.phase : null;
        run.paused = phaseName === "awaiting_approval" || Boolean(snap.approval);
        if (run.paused) {
          setPhase(run.cancellation ? "cancelling" : "awaiting_approval");
          if (!run.cancellation) announce("Snapshot loaded. Approval required.");
        } else if (phaseName === "done" || (snap.result && !phaseName)) {
          run.cancellation = null;
          setPhase("done");
          announce("Snapshot loaded. Run finished.");
        } else if (phaseName === "error") {
          run.cancellation = null;
          setError(typeof snap.message === "string" ? snap.message : "Run failed.");
          setPhase("error");
          announce("Run failed.");
        } else {
          setPhase(run.cancellation ? "cancelling" : "running");
        }
        break;
      }
      case "done": {
        run.cancellation = null;
        const d = data as unknown as TriageResult;
        setResult((r) => ({ ...(r ?? ({} as TriageResult)), ...d, thread_id: d.thread_id ?? r?.thread_id ?? "" }));
        setDeliveryState(typeof d.delivery_state === "string" ? d.delivery_state : null);
        setApproval(null);
        setPhase("done");
        announce(`Run finished. Status ${d.status ?? "done"}.`);
        break;
      }
      case "error":
        run.cancellation = null;
        setError(String(data.message ?? "triage failed"));
        setPhase("error");
        announce("Run failed.");
        break;
    }
  }, [announce, push, sendQueuedCancellation]);

  const openClaim = async (id: string) => {
    const cancellation = runRef.current.cancellation;
    if (cancellation && !cancellation.response) return;
    const gen = ++genRef.current;
    abortRef.current?.abort();
    triageLock.current = false;
    submitLock.current = false;
    selectedIdRef.current = id;
    runRef.current = { claimId: id, threadId: null, runId: null, cursor: "", cancellation: null };
    setSelected(null);
    resetRun();
    setPhase("loading");
    setError(null);
    announce(`Loading claim ${id}.`);
    try {
      const detail = await getClaim(id, reviewerId ?? "");
      if (gen !== genRef.current) return;
      setSelected(detail);
      setPhase("idle");
      announce(`Opened claim ${id}.`);
    } catch (e) {
      if (gen === genRef.current) {
        setError(String(e));
        setPhase("error");
      }
    }
  };

  const runTriage = () => {
    const claim = selected;
    if (!claim || claim.claim_id !== selectedIdRef.current || phase === "loading" ||
        triageLock.current || phase === "awaiting_approval" ||
        phase === "submitting" || phase === "cancelling") return;
    triageLock.current = true;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    genRef.current += 1;
    const gen = genRef.current;
    const claimId = claim.claim_id;
    runRef.current = { claimId, threadId: null, runId: null, cursor: "", cancellation: null };
    resetRun();
    setPhase("running");
    setError(null);
    announce(`Triage started for ${claimId}.`);
    const idempotencyKey = crypto.randomUUID();
    startTriage(claimId, reviewerId ?? "", idempotencyKey,
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, ac.signal)
      .then(async (res) => {
        if (ac.signal.aborted || gen !== genRef.current) return;
        triageLock.current = false;
        const run = runRef.current;
        run.cursor = res.cursor;
        if (res.threadId) run.threadId = res.threadId;
        if (res.runId) run.runId = res.runId;
        sendQueuedCancellation(run);
        // Approval pauses close the command stream. Reattach after the cancel
        // request so the read route can report what the server recorded.
        if (run.cancellation?.response && run.threadId) {
          await run.cancellation.response;
          if (!run.cancellation || ac.signal.aborted || gen !== genRef.current) return;
          await streamClaimEvents(claimId, run.threadId, reviewerId ?? "", idempotencyKey,
            (ev) => { if (gen === genRef.current) handleEvent(ev); }, ac.signal, run.cursor);
        }
      })
      .catch((e) => {
        if (ac.signal.aborted || gen !== genRef.current) return;
        triageLock.current = false;
        runRef.current.cancellation = null;
        if (e instanceof ApiError && e.status === 409) {
          reloadSnapshot(claimId, gen, ac.signal);
        } else {
          setError(String(e));
          setPhase("error");
          announce("Triage failed to start.");
        }
      });
  };

  /** Reconnect through the read route with no cursor: the server returns an
   *  authorized snapshot, then live events above its watermark. */
  const reloadSnapshot = (claimId: string, gen: number, signal?: AbortSignal) => {
    const threadId = runRef.current.threadId;
    if (!threadId) { setPhase("error"); setError("No active run to reload."); return; }
    setPhase("running");
    setError(null);
    announce("Reloading the current proposal snapshot.");
    streamClaimEvents(claimId, threadId, reviewerId ?? "", crypto.randomUUID(),
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, signal, "")
      .catch((e) => {
        if (signal?.aborted || gen !== genRef.current) return;
        setError(String(e));
        setPhase("error");
      });
  };

  const reconnect = () => {
    const run = runRef.current;
    if (!selected || !run.threadId) { runTriage(); return; }
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const gen = genRef.current;
    setPhase("running");
    setError(null);
    streamClaimEvents(selected.claim_id, run.threadId, reviewerId ?? "", crypto.randomUUID(),
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, ac.signal, run.cursor)
      .then((res) => { run.cursor = res.cursor; })
      .catch((e) => {
        if (ac.signal.aborted || gen !== genRef.current) return;
        setError(String(e));
        setPhase("error");
      });
  };

  /** Explicit stop: ask the server to fence the run, then keep the subscription
   *  open until the server reports a terminal state. */
  const stop = () => {
    const run = runRef.current;
    if (run.cancellation) return;
    run.cancellation = {};
    setPhase("cancelling");
    announce("Cancellation requested. Waiting for the server.");
    sendQueuedCancellation(run);
  };

  const decide = (choice: "approve" | "edit" | "reject") => {
    const a = approval;
    const claim = selected;
    if (!a || !claim || submitLock.current || phase === "cancelling") return;
    const trimmed = note.trim();
    const override = editAmount.trim() === "" ? null : Number(editAmount);
    if (choice === "edit" && (override == null || Number.isNaN(override) || !trimmed)) {
      setError("An edited payout requires an amount and a note.");
      return;
    }
    if (choice === "reject" && !trimmed) {
      setError("A rejection requires a reason.");
      return;
    }
    submitLock.current = true;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const gen = genRef.current;
    const claimId = claim.claim_id;
    setPhase("submitting");
    setError(null);
    announce(`Submitting ${choice} for proposal v${a.proposalVersion ?? "?"}.`);
    submitApproval(a.threadId, claimId, reviewerId ?? "", crypto.randomUUID(),
      {
        choice,
        expectedClaimVersion: a.claimVersion ?? 0,
        expectedProposalVersion: a.proposalVersion ?? 0,
        note: trimmed || undefined,
        payoutOverride: choice === "edit" ? override : null,
      },
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, ac.signal, runRef.current.cursor)
      .then((res) => {
        if (ac.signal.aborted || gen !== genRef.current) return;
        submitLock.current = false;
        runRef.current.cursor = res.cursor;
        if (res.threadId) runRef.current.threadId = res.threadId;
        if (res.runId) runRef.current.runId = res.runId;
      })
      .catch((e) => {
        if (ac.signal.aborted || gen !== genRef.current) return;
        submitLock.current = false;
        if (e instanceof ApiError && e.status === 409) {
          // Stale proposal or claim: drop local review state and reload the
          // authorized snapshot before the reviewer tries again.
          setApproval(null);
          setPhase("running");
          announce("Proposal changed. Reloading the current snapshot.");
          reloadSnapshot(claimId, gen, ac.signal);
        } else {
          setError(String(e));
          setPhase("awaiting_approval");
          announce("Approval submission failed.");
        }
      });
  };

  const busy = phase === "running" || phase === "cancelling" || phase === "submitting";
  const ageDays = (d: string) => Math.max(0, Math.floor((Date.now() - new Date(d).getTime()) / 86400000));

  const signIn = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      const result = await apiLogin(loginId, password);
      setReviewerId(result.reviewer_id);
      setPassword("");
      announce("Signed in.");
    } catch (e) {
      setError(String(e));
    }
  };

  const signOut = () => {
    clearSession();
    setReviewerId(null);
    setClaims([]);
    setSelected(null);
    resetRun();
  };

  if (!reviewerId || !getStoredToken()) {
    return (
      <main className="detail">
        <section className="statement">
          <h1>ClaimSense</h1>
          <h2>Reviewer sign in</h2>
          {error && <p className="error" role="alert">{error}</p>}
          <form onSubmit={signIn}>
            <label>Reviewer ID
              <input value={loginId} onChange={(e) => setLoginId(e.target.value)} autoComplete="username" />
            </label>
            <label>Password
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
            </label>
            <button type="submit">Sign in</button>
          </form>
        </section>
      </main>
    );
  }

  return (
    <div className="layout">
      <p className="sr-only" role="status" aria-live="polite">{announcement}</p>
      <aside className="queue">
        <h1>ClaimSense</h1>
        <p className="sub">Aster General Insurance — triage copilot</p>
        <p className="sub">Reviewer: {reviewerId}</p>
        <button type="button" className="ghost" onClick={signOut}>Sign out</button>
        <ul className="claim-list">
          {claims.map((c) => (
            <li key={c.claim_id}>
              <button type="button"
                className={`claim-row ${selected?.claim_id === c.claim_id ? "active" : ""}`}
                aria-current={selected?.claim_id === c.claim_id ? "true" : undefined}
                disabled={phase === "cancelling" && !runRef.current.cancellation?.response}
                onClick={() => openClaim(c.claim_id)}>
                <div className="row-top">
                  <strong>{c.claim_id}</strong>
                  <span className="badge">{c.product}</span>
                </div>
                <div className="row-sub">{c.claim_type} · {inr(c.claimed_amount)} · {ageDays(c.incident_date)}d ago</div>
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <main className="detail">
        {phase === "loading" && <p className="muted">Loading claim…</p>}
        {!selected && phase === "idle" && <p className="muted">Select a claim from the queue.</p>}
        {error && <p className="error" role="alert">{error}</p>}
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
              <button type="button" onClick={runTriage}
                disabled={busy || phase === "awaiting_approval"}>
                {phase === "running" || phase === "cancelling" ? "Triaging…" : "Start triage"}
              </button>
              {(phase === "running" || phase === "cancelling") && (
                <button type="button" className="ghost" onClick={stop} disabled={phase === "cancelling"}>
                  {phase === "cancelling" ? "Stopping…" : "Stop"}
                </button>
              )}
              {phase === "error" && (
                <button type="button" className="ghost" onClick={reconnect}>Retry</button>
              )}
            </div>

            {(log.length > 0 || result) && (
              <section className="stream" aria-label="Progress">
                {log.map((l, i) => (
                  <div key={i} className={`log ${l.kind}`}>{l.text}</div>
                ))}
              </section>
            )}

            {result && (
              <section className={`result ${String(result.decision ?? "").toLowerCase()}`}>
                <h3>Recommendation: {result.decision ?? "—"}</h3>
                <p className="muted">
                  status {result.status ?? "—"}
                  {result.claim_version != null && ` · claim v${result.claim_version}`}
                  {result.proposal_version != null && ` · proposal v${result.proposal_version}`}
                  {result.latency_ms != null && ` · ${result.latency_ms}ms`}
                </p>
                {result.decision === "COVERED" && result.payout_amount != null && (
                  <div className="payout">
                    <p><strong>Payout:</strong> {inr(result.payout_amount)}</p>
                    <p className="muted">claimed {inr(selected.claimed_amount)}{result.thread_id ? ` · thread ${result.thread_id}` : ""}</p>
                  </div>
                )}
                {(result.missing_documents ?? []).length > 0 &&
                  <p><strong>Missing documents:</strong> {(result.missing_documents ?? []).join(", ")}</p>}
                {(result.fraud_indicators ?? []).length > 0 && (
                  <p className="flags"><strong>Fraud flags:</strong>{" "}
                    {(result.fraud_indicators ?? []).map((f) => <span key={f} className="badge flag">{f}</span>)}
                  </p>
                )}
                {result.primary_clause && <p><strong>Primary clause:</strong> {result.primary_clause}</p>}
                {result.citation_snapshots && result.citation_snapshots.length > 0 ? (
                  <div className="citations">
                    {result.citation_snapshots.map((c) => (
                      <details key={c.clause_id} className="citation">
                        <summary>{c.clause_id}{c.title ? ` — ${c.title}` : ""}</summary>
                        <p>{c.text}</p>
                        <p className="muted">
                          policy {c.policy_version ?? "?"} · hash {c.content_hash ?? "?"} · score {c.score}
                        </p>
                      </details>
                    ))}
                  </div>
                ) : (result.cited_clauses ?? []).length > 0 ? (
                  <p className="muted">cited: {(result.cited_clauses ?? []).join(", ")}</p>
                ) : null}
                {result.rationale && <p>{result.rationale}</p>}
                <p className="muted">
                  {result.status === "recorded" ? "Decision recorded" : result.status}
                  {payoutActionId && ` · simulated payout ${(deliveryState ?? "pending").toLowerCase()}`}
                  {" · "}{usageLine(result)}
                  {payoutReceipt && ` · receipt ${payoutReceipt}`}
                </p>
              </section>
            )}

            {approval && (phase === "awaiting_approval" || phase === "submitting") && (
              <section className="approval">
                <h3>Approval required</h3>
                <p>
                  Proposal v{approval.proposalVersion ?? "?"} under review
                  {approval.claimVersion != null && ` · claim v${approval.claimVersion}`}.
                  {result?.decision ? ` Recommendation: ${result.decision}` : ""}
                  {result?.payout_amount != null && result.decision === "COVERED"
                    ? ` · payout ${inr(result.payout_amount)}` : ""}
                </p>
                <label className="field">
                  Note{approval.proposalVersion != null ? " (required for edit or rejection)" : ""}
                  <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} />
                </label>
                <label className="field">
                  Payout override (INR, edit only)
                  <input value={editAmount} onChange={(e) => setEditAmount(e.target.value)} inputMode="numeric" />
                </label>
                <div className="actions">
                  <button type="button" onClick={() => decide("approve")} disabled={phase === "submitting"}>
                    {phase === "submitting" ? "Submitting…" : "Approve"}
                  </button>
                  <button type="button" className="ghost" onClick={() => decide("edit")} disabled={phase === "submitting"}>
                    Approve with edit
                  </button>
                  <button type="button" className="danger" onClick={() => decide("reject")} disabled={phase === "submitting"}>
                    Reject
                  </button>
                </div>
              </section>
            )}

          </>
        )}
      </main>
    </div>
  );
}
