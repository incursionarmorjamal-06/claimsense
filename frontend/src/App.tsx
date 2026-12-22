import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type { AppRole, ClaimDetail, ClaimSummary, ReplaySnapshot, StreamEvent, TriageResult, WorkspaceView } from "./api";
import {
  ApiError, cancelRun, clearSession, getAutoTriage, getClaim, getPayoutStatus, getStoredReviewer, getStoredRole,
  getStoredToken, login as apiLogin, listClaims, SESSION_EXPIRED_EVENT, setAutoTriage,
  startTriage, streamClaimEvents, submitApproval,
} from "./api";
import { AdminConsole, DevConsole, LeaderDashboard } from "./dashboards";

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
  requestKey?: string; // Original triage start key required by approval and replay.
  cancellation: { response?: Promise<void> } | null;
  paused?: boolean;
}

const inr = (n: number) => `INR ${n.toLocaleString("en-IN")}`;

const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

function defaultView(role: AppRole | null): WorkspaceView {
  if (role === "leader") return "roi";
  if (role === "dev") return "dev";
  if (role === "admin") return "admin";
  return "claims";
}

function roleLabel(role: AppRole): string {
  return role.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function usageLine(r: { tokens?: number | null; cost_usd?: number | null; usage_status?: string }): string {
  if (r.usage_status === "unknown" || (r.tokens == null && r.cost_usd == null)) {
    return "Usage: unavailable";
  }
  const parts: string[] = [];
  if (r.tokens != null) parts.push(`${r.tokens.toLocaleString()} tokens`);
  if (r.cost_usd != null) parts.push(`$${r.cost_usd.toFixed(4)}`);
  return `Usage: ${parts.join(" · ") || "unavailable"}${r.usage_status ? ` (${r.usage_status})` : ""}`;
}

type WorkflowStage = {
  id: "activity" | "recommendation" | "decision";
  title: string;
  summary: ReactNode;
  body: ReactNode;
};

function Workflow({ stages, initialStage }: {
  stages: WorkflowStage[];
  initialStage: WorkflowStage["id"];
}) {
  const [expanded, setExpanded] = useState<WorkflowStage["id"] | null>(initialStage);

  return (
    <section className="surface-card workflow-card" aria-labelledby="workflow-heading">
      <h3 id="workflow-heading">Triage workflow</h3>
      <ol className="workflow-list">
        {stages.map(({ id, title, summary }, index) => (
          <li className="workflow-step" key={id}>
            <button
              type="button"
              id={`workflow-${id}-toggle`}
              className="workflow-toggle"
              aria-expanded={id === expanded}
              aria-controls={`workflow-${id}`}
              onClick={() => setExpanded(id === expanded ? null : id)}
            >
              <span className="workflow-number" aria-hidden="true">{index + 1}</span>
              <span className="workflow-labels">
                <span className="workflow-title">{title}</span>
                <span className="workflow-summary">{summary}</span>
              </span>
              <span className="workflow-chevron" aria-hidden="true" />
            </button>
          </li>
        ))}
      </ol>
      {stages.map(({ id, title, body }) => (
        <section
          key={id}
          id={`workflow-${id}`}
          className="workflow-panel"
          aria-labelledby={`workflow-${id}-heading`}
          hidden={id !== expanded}
        >
          <h4 id={`workflow-${id}-heading`}>{title}</h4>
          {body}
        </section>
      ))}
    </section>
  );
}

export default function App() {
  const [claims, setClaims] = useState<ClaimSummary[]>([]);
  const [queueLoading, setQueueLoading] = useState(true);
  const [queueError, setQueueError] = useState<string | null>(null);
  const [queueAttempt, setQueueAttempt] = useState(0);
  const [queueQuery, setQueueQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [selected, setSelected] = useState<ClaimDetail | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [log, setLog] = useState<LogLine[]>([]);
  const [result, setResult] = useState<TriageResult | null>(null);
  const [approval, setApproval] = useState<ApprovalState | null>(null);
  const [deliveryState, setDeliveryState] = useState<string | null>(null);
  const [payoutReceipt, setPayoutReceipt] = useState<string | null>(null);
  const [error, setError] = useState<string | { kind: "payout-limit" } | null>(null);
  const [note, setNote] = useState("");
  const [editAmount, setEditAmount] = useState("");
  const [announcement, setAnnouncement] = useState("");
  const [reviewerId, setReviewerId] = useState<string | null>(getStoredReviewer());
  const [role, setRole] = useState<AppRole>(() => getStoredRole() ?? "reviewer");
  const [view, setView] = useState<WorkspaceView>(() => defaultView(getStoredRole()));
  const [loginId, setLoginId] = useState("");
  const [password, setPassword] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [autoTriage, setAutoTriageEnabled] = useState(false);
  const [autoTriageAvailable, setAutoTriageAvailable] = useState(false);
  const [autoTriageSaving, setAutoTriageSaving] = useState(false);
  const [autoTriageError, setAutoTriageError] = useState("");
  const autoTriageRequest = useRef<AbortController | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const runRef = useRef<RunRef>({ claimId: "", threadId: null, runId: null, cursor: "", cancellation: null });
  const savedRuns = useRef(new Map<string, { run: RunRef; note: string; editAmount: string }>());
  const genRef = useRef(0);
  const selectedIdRef = useRef<string | null>(null);
  const triageLock = useRef(false);
  const submitLock = useRef(false);

  const claimsVisible = (role === "reviewer" || role === "admin") && view === "claims";

  useEffect(() => {
    setAutoTriageEnabled(false);
    setAutoTriageAvailable(false);
    setAutoTriageSaving(false);
    setAutoTriageError("");
    if (!claimsVisible || !reviewerId || !getStoredToken()) return;
    const controller = new AbortController();
    autoTriageRequest.current = controller;
    getAutoTriage(reviewerId, controller.signal)
      .then(({ enabled, available }) => {
        if (controller.signal.aborted) return;
        setAutoTriageEnabled(enabled);
        setAutoTriageAvailable(available);
      })
      .catch(() => {
        if (!controller.signal.aborted) setAutoTriageError("Auto-triage status unavailable.");
      });
    return () => {
      autoTriageRequest.current = null;
      controller.abort();
    };
  }, [claimsVisible, reviewerId]);

  useEffect(() => {
    let active = true;
    if (!claimsVisible || !reviewerId || !getStoredToken()) {
      setClaims([]);
      setQueueError(null);
      setQueueLoading(false);
      return () => { active = false; };
    }

    setQueueLoading(true);
    setQueueError(null);
    listClaims(reviewerId)
      .then((items) => {
        if (!active) return;
        setClaims(items);
        setQueueError(null);
      })
      .catch((e) => {
        if (active) setQueueError(String(e));
      })
      .finally(() => {
        if (active) setQueueLoading(false);
      });
    return () => { active = false; };
  }, [claimsVisible, queueAttempt, reviewerId, role, view]);

  useEffect(() => {
    if (!claimsVisible || !reviewerId || !getStoredToken()) return;
    let active = true;
    let pending = false;
    const timer = window.setInterval(() => {
      if (pending) return;
      pending = true;
      listClaims(reviewerId)
        .then((items) => { if (active) { setClaims(items); setQueueError(null); } })
        .catch((e) => { if (active) setQueueError(String(e)); })
        .finally(() => { pending = false; });
    }, 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, [claimsVisible, queueAttempt, reviewerId]);

  const payoutActionId = result?.status === "recorded" ? result.action_id : null;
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

  useEffect(() => {
    const onSessionExpired = () => {
      abortRef.current?.abort();
      abortRef.current = null;
      genRef.current += 1;
      runRef.current = { claimId: "", threadId: null, runId: null, cursor: "", cancellation: null };
      savedRuns.current.clear();
      clearSession();
      setReviewerId(null);
      setRole("reviewer");
      setView("claims");
      setClaims([]);
      setQueueError(null);
      setQueueLoading(false);
      setSelected(null);
      setError(null);
      setAuthNotice("Your session expired. Sign in again.");
      setPhase("idle");
      resetRun();
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
  }, [resetRun]);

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
  }, [announce, reviewerId]);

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
        setQueueAttempt((n) => n + 1);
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
        setQueueAttempt((n) => n + 1);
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
    const run = runRef.current;
    if (id === selectedIdRef.current && phase !== "error") return;
    if (submitLock.current || (run.cancellation && !run.cancellation.response)) return;
    if (run.requestKey) savedRuns.current.set(run.claimId, { run, note, editAmount });
    const previous = savedRuns.current.get(id);
    const gen = ++genRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    triageLock.current = false;
    selectedIdRef.current = id;
    runRef.current = previous?.run ?? { claimId: id, threadId: null, runId: null, cursor: "", cancellation: null };
    setSelected(null);
    resetRun();
    setPhase("loading");
    setError(null);
    announce(`Loading claim ${id}.`);
    try {
      const detail = await getClaim(id, reviewerId ?? "");
      if (gen !== genRef.current) return;
      setSelected(detail);
      if (previous) {
        setNote(previous.note);
        setEditAmount(previous.editAmount);
        if (previous.run.threadId) {
          reloadSnapshot(id, gen, controller.signal);
        } else if (previous.run.requestKey) {
          setPhase("running");
          announce(`Reconnecting to triage for ${id}.`);
          attachStart(id, previous.run.requestKey, gen, controller.signal);
        }
      } else if (detail.latest_run) {
        runRef.current.threadId = detail.latest_run.thread_id;
        runRef.current.runId = detail.latest_run.thread_id;
        runRef.current.requestKey = detail.latest_run.request_key;
        reloadSnapshot(id, gen, controller.signal);
      } else {
        setPhase("idle");
        announce(`Opened claim ${id}.`);
      }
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
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    genRef.current += 1;
    const gen = genRef.current;
    const claimId = claim.claim_id;
    const requestKey = crypto.randomUUID();
    runRef.current = { claimId, threadId: null, runId: null, cursor: "", requestKey, cancellation: null };
    resetRun();
    setPhase("running");
    setError(null);
    announce(`Triage started for ${claimId}.`);
    attachStart(claimId, requestKey, gen, ac.signal);
  };

  const toggleAutoTriage = async (enabled: boolean) => {
    const controller = autoTriageRequest.current;
    if (!reviewerId || !controller || autoTriageSaving) return;
    setAutoTriageSaving(true);
    setAutoTriageError("");
    try {
      await setAutoTriage(reviewerId, enabled, controller.signal);
      if (controller.signal.aborted) return;
      setAutoTriageEnabled(enabled);
      announce(enabled ? "Auto-triage enabled." : "Auto-triage disabled.");
    } catch {
      if (!controller.signal.aborted) setAutoTriageError("Could not update auto-triage.");
    } finally {
      if (!controller.signal.aborted) setAutoTriageSaving(false);
    }
  };

  const attachStart = (claimId: string, requestKey: string, gen: number, signal: AbortSignal) => {
    triageLock.current = true;
    startTriage(claimId, reviewerId ?? "", requestKey,
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, signal)
      .then(async (res) => {
        if (signal.aborted || gen !== genRef.current) return;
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
          if (!run.cancellation || signal.aborted || gen !== genRef.current) return;
          await streamClaimEvents(claimId, run.threadId, reviewerId ?? "", requestKey,
            (ev) => { if (gen === genRef.current) handleEvent(ev); }, signal, run.cursor);
        }
      })
      .catch(async (e) => {
        if (signal.aborted || gen !== genRef.current) return;
        triageLock.current = false;
        runRef.current.cancellation = null;
        if (e instanceof ApiError && e.status === 409) {
          try {
            const detail = await getClaim(claimId, reviewerId ?? "");
            if (signal.aborted || gen !== genRef.current) return;
            if (detail.latest_run) {
              setSelected(detail);
              runRef.current.threadId = detail.latest_run.thread_id;
              runRef.current.runId = detail.latest_run.thread_id;
              runRef.current.requestKey = detail.latest_run.request_key;
              reloadSnapshot(claimId, gen, signal);
              return;
            }
          } catch (reloadError) {
            e = reloadError;
          }
        }
        if (signal.aborted || gen !== genRef.current) return;
        setError(String(e));
        setPhase("error");
        announce("Triage failed to start.");
      });
  };

  /** Reconnect through the read route with no cursor: the server returns an
   *  authorized snapshot, then live events above its watermark. */
  const reloadSnapshot = (claimId: string, gen: number, signal?: AbortSignal) => {
    const { threadId, requestKey } = runRef.current;
    if (!threadId || !requestKey) { setPhase("error"); setError("No active run to reload."); return; }
    setPhase("running");
    setError(null);
    announce("Reloading the current proposal snapshot.");
    streamClaimEvents(claimId, threadId, reviewerId ?? "", requestKey,
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, signal, "")
      .catch((e) => {
        if (signal?.aborted || gen !== genRef.current) return;
        setError(String(e));
        setPhase("error");
      });
  };

  const reconnect = () => {
    const run = runRef.current;
    if (!selected || !run.requestKey) { runTriage(); return; }
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const gen = genRef.current;
    setPhase("running");
    setError(null);
    if (!run.threadId) {
      attachStart(selected.claim_id, run.requestKey, gen, ac.signal);
      return;
    }
    streamClaimEvents(selected.claim_id, run.threadId, reviewerId ?? "", run.requestKey,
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
    const { requestKey, threadId } = runRef.current;
    if (!requestKey || a.threadId !== threadId) {
      setApproval(null);
      setPhase("error");
      setError("This proposal is no longer attached to your triage run. Start triage again to review a new proposal.");
      return;
    }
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
    const timeout = window.setTimeout(() => {
      if (gen !== genRef.current || ac.signal.aborted) return;
      ac.abort();
      submitLock.current = false;
      setError("Approval is taking longer than expected. Checking the current server state.");
      setPhase("running");
      const recovery = new AbortController();
      abortRef.current = recovery;
      reloadSnapshot(claimId, gen, recovery.signal);
    }, 30000);
    submitApproval(a.threadId, claimId, reviewerId ?? "", requestKey,
      {
        choice,
        expectedClaimVersion: a.claimVersion ?? 0,
        expectedProposalVersion: a.proposalVersion ?? 0,
        note: trimmed || undefined,
        payoutOverride: choice === "edit" ? override : null,
      },
      (ev) => { if (gen === genRef.current) handleEvent(ev); }, ac.signal, runRef.current.cursor)
      .then((res) => {
        window.clearTimeout(timeout);
        if (ac.signal.aborted || gen !== genRef.current) return;
        submitLock.current = false;
        runRef.current.cursor = res.cursor;
        if (res.threadId) runRef.current.threadId = res.threadId;
        if (res.runId) runRef.current.runId = res.runId;
      })
      .catch((e) => {
        window.clearTimeout(timeout);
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
          if (e instanceof ApiError && e.status === 422 && e.message === "payout exceeds reviewer limit") {
            setError({ kind: "payout-limit" });
          } else {
            setError(String(e));
          }
          setPhase("awaiting_approval");
          announce("Approval submission failed.");
        }
      });
  };

  const busy = phase === "running" || phase === "cancelling" || phase === "submitting";
  const review = phase === "awaiting_approval" || phase === "submitting" ? approval : null;
  const initialStage = review ? "decision" : result ? "recommendation" : "activity";
  const selectedStatus = selected
    ? (claims.find((claim) => claim.claim_id === selected.claim_id)?.status ?? selected.status)
    : "";
  const formatStatus = (value: string) =>
    value.replace(/[_-]+/g, " ")
      .replace(/\b\w/g, (letter) => letter.toUpperCase())
      .replace(/\bsiu\b/gi, "SIU");
  const availableStatuses = new Set(claims.map((claim) => claim.status).filter(Boolean));
  if (statusFilter !== "all") availableStatuses.add(statusFilter);
  const statusOptions = [...availableStatuses].sort();
  const queueCounts = [
    { label: "Claims in queue", count: claims.length },
    { label: "Open", count: claims.filter(({ status }) => status === "open").length },
    { label: "Awaiting approval", count: claims.filter(({ status }) => status === "approval_required").length },
    { label: "Needs information", count: claims.filter(({ status }) => status === "needs_info").length },
  ];
  const normalizedQuery = queueQuery.trim().toLocaleLowerCase();
  const visibleClaims = claims.filter((claim) => {
    const matchesQuery = [claim.claim_id, claim.product, claim.claim_type, claim.status, formatStatus(claim.status)]
      .some((value) => value.toLocaleLowerCase().includes(normalizedQuery));
    return matchesQuery && (statusFilter === "all" || claim.status === statusFilter);
  });
  const ageDays = (d: string) => {
    const timestamp = new Date(d).getTime();
    return Number.isFinite(timestamp)
      ? Math.max(0, Math.floor((Date.now() - timestamp) / 86400000))
      : null;
  };
  const statusClass = (value: string) =>
    value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

  const signIn = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (authBusy) return;
    setError(null);
    setAuthNotice(null);
    setAuthBusy(true);
    try {
      const result = await apiLogin(loginId.trim(), password);
      setReviewerId(result.reviewer_id);
      setRole(result.role);
      setView(defaultView(result.role));
      setPassword("");
      announce("Signed in.");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setAuthBusy(false);
    }
  };

  const signOut = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    genRef.current += 1;
    runRef.current = { claimId: "", threadId: null, runId: null, cursor: "", cancellation: null };
    savedRuns.current.clear();
    clearSession();
    setReviewerId(null);
    setRole("reviewer");
    setView("claims");
    setClaims([]);
    setQueueError(null);
    setQueueLoading(false);
    setSelected(null);
    setError(null);
    setLoginId("");
    setPassword("");
    setAuthNotice(null);
    setPhase("idle");
    resetRun();
  };

  if (!reviewerId || !getStoredToken()) {
    return (
      <main className="signin-shell">
        <section className="signin-visual" aria-label="ClaimSense claims operations">
          <div className="signin-brand">
            <span className="brand-mark" aria-hidden="true">C</span>
            <div className="brand-copy">
              <strong>ClaimSense</strong>
              <span>Claims operations</span>
            </div>
          </div>

          <div className="signin-story">
            <p className="signin-kicker">Aster General Insurance</p>
            <h1>Claims operations.</h1>
            <p className="signin-lede">
              Follow each claim from intake through evidence review to a carefully reviewed decision.
            </p>
            <ol className="signin-steps" aria-label="Claims workflow">
              <li>Intake</li>
              <li>Review</li>
              <li>Delivery</li>
            </ol>
          </div>

          <p className="signin-footnote">Claims handler workspace · Authorized reviewer access</p>
        </section>

        <section className="signin-panel" aria-labelledby="signin-title">
          <div className="signin-card">
            <p className="signin-panel-kicker">Workspace sign in</p>
            <h2 id="signin-title">Sign in</h2>
            <p className="signin-description">
              Use your assigned credentials to open the claims, ROI, dev, or admin workspace.
            </p>

            {authNotice && <p className="signin-notice" role="status">{authNotice}</p>}
            {typeof error === "string" && <p className="signin-error" role="alert">{error}</p>}

            <form className="signin-form" onSubmit={signIn}>
              <div className="signin-field">
                <label htmlFor="reviewer-id">User ID</label>
                <input
                  id="reviewer-id"
                  name="reviewerId"
                  value={loginId}
                  onChange={(e) => setLoginId(e.target.value)}
                  autoComplete="username"
                  autoCapitalize="none"
                  minLength={3}
                  maxLength={128}
                  pattern="[A-Za-z0-9._-]+"
                  required
                />
              </div>
              <div className="signin-field">
                <label htmlFor="reviewer-password">Password</label>
                <input
                  id="reviewer-password"
                  name="password"
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="current-password"
                  minLength={8}
                  required
                />
              </div>
              <button className="signin-submit" type="submit" disabled={authBusy}>
                {authBusy ? "Signing you in…" : "Sign in"}
              </button>
              <p className="signin-access-note" aria-live="polite">
                {authBusy ? "Checking your credentials." : "Accounts are created by an administrator."}
              </p>
            </form>
          </div>
        </section>
      </main>
    );
  }

  if (role === "leader") {
    return (
      <LeaderDashboard
        reviewerId={reviewerId} role={role} activeView="roi"
        onNavigate={setView} onSignOut={signOut}
      />
    );
  }
  if (role === "dev") {
    return (
      <DevConsole
        reviewerId={reviewerId} role={role} activeView="dev"
        onNavigate={setView} onSignOut={signOut}
      />
    );
  }
  if (role === "admin" && view !== "claims") {
    if (view === "roi") {
      return <LeaderDashboard reviewerId={reviewerId} role={role} activeView="roi" onNavigate={setView} onSignOut={signOut} />;
    }
    if (view === "dev") {
      return <DevConsole reviewerId={reviewerId} role={role} activeView="dev" onNavigate={setView} onSignOut={signOut} />;
    }
    return <AdminConsole reviewerId={reviewerId} role={role} activeView="admin" onNavigate={setView} onSignOut={signOut} />;
  }

  const navViews = role === "admin"
    ? (["claims", "roi", "dev", "admin"] as const)
    : (["claims"] as const);
  const activeView = role === "admin" ? view : "claims";

  return (
    <div className="app-shell">
      <p className="sr-only" role="status" aria-live="polite">{announcement}</p>
      <aside className="sidebar">
        <div className="brand-lockup">
          <span className="brand-mark" aria-hidden="true">C</span>
          <div className="brand-copy">
            <strong>ClaimSense</strong>
            <span>Claims operations</span>
          </div>
        </div>
        <div className="sidebar-section">
          <p className="sidebar-label">Workspace</p>
          <nav aria-label="Workspace navigation">
            {navViews.map((item) => (
              <button
                key={item}
                type="button"
                className={`nav-item ${activeView === item ? "active" : ""}`}
                aria-current={activeView === item ? "page" : undefined}
                onClick={() => setView(item)}
              >
                <span className="nav-icon" aria-hidden="true">{item === "claims" ? "▦" : item === "roi" ? "◔" : item === "dev" ? "⌁" : "⚙"}</span>
                <span>{item === "claims" ? "Claims" : item === "roi" ? "ROI" : item === "dev" ? "Dev" : "Admin"}</span>
                {item === "claims" && <span className="nav-count" aria-hidden="true">{claims.length}</span>}
              </button>
            ))}
          </nav>
        </div>
        <div className="sidebar-footer">
          <span className="reviewer-avatar" aria-hidden="true">{reviewerId.slice(0, 1).toUpperCase()}</span>
          <div className="reviewer-details">
            <span>Signed in as</span>
            <strong>{reviewerId}</strong>
            <em>{role}</em>
          </div>
        </div>
      </aside>

      <div className="app-main">
        <header className="topbar">
          <div className="breadcrumbs">
            <span>Aster General Insurance</span>
            <span aria-hidden="true">/</span>
            <strong>Claims operations</strong>
          </div>
          <div className="topbar-actions">
            <span className="topbar-context">{role === "admin" ? "Admin workspace" : "Handler workspace"}</span>
            <label className="auto-triage-toggle">
              <input
                type="checkbox"
                checked={autoTriage}
                disabled={!autoTriageAvailable || autoTriageSaving}
                onChange={(e) => toggleAutoTriage(e.target.checked)}
              />
              Auto-triage
            </label>
            {autoTriageError && <span role="status">{autoTriageError}</span>}
            <button type="button" className="signout-button" onClick={signOut}>Sign out</button>
          </div>
        </header>

        <main className="page-content" id="claims-workspace">
          <header className="page-heading">
            <div>
              <p className="eyebrow">Claims operations</p>
              <h1>Claims workspace</h1>
              <p className="page-subtitle">Review claim evidence, triage recommendations, and proposed decisions.</p>
            </div>
          </header>

          <dl className="queue-stats" aria-label="Claims queue counts">
            {queueCounts.map(({ label, count }) => (
              <div key={label} className="queue-summary">
                <dt>{label}</dt>
                <dd>{queueLoading || queueError ? "—" : count}</dd>
              </div>
            ))}
          </dl>

          <div className="workspace-grid">
            <section className="queue-panel" aria-labelledby="queue-title">
              <div className="panel-heading">
                <div>
                  <h2 id="queue-title">Claims queue</h2>
                  <p>Select a claim to open its review workspace.</p>
                </div>
                <span className="queue-count">{visibleClaims.length} shown</span>
              </div>

              <div className="queue-controls">
                <label htmlFor="claim-search">Search claims</label>
                <input
                  id="claim-search"
                  type="search"
                  value={queueQuery}
                  onChange={(e) => setQueueQuery(e.target.value)}
                  placeholder="ID, product, or status"
                />
                <label htmlFor="claim-status">Filter by status</label>
                <select id="claim-status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                  <option value="all">All statuses</option>
                  {statusOptions.map((status) => (
                    <option key={status} value={status}>{formatStatus(status)}</option>
                  ))}
                </select>
              </div>

              {queueError && (
                <div className="queue-error" role="alert">
                  <strong>Claims could not be loaded</strong>
                  <p>{queueError}</p>
                  <button type="button" className="button button-secondary" onClick={() => setQueueAttempt((attempt) => attempt + 1)}>
                    Retry loading claims
                  </button>
                </div>
              )}
              {queueLoading && <p className="queue-message" role="status">Loading claims…</p>}
              {!queueLoading && !queueError && claims.length === 0 && (
                <p className="queue-message">There are no claims available in this workspace.</p>
              )}
              {!queueLoading && !queueError && claims.length > 0 && visibleClaims.length === 0 && (
                <p className="queue-message">No claims match these search and filter settings.</p>
              )}

              <ul className="claim-list">
                {!queueLoading && !queueError && visibleClaims.map((claim) => {
                  const age = ageDays(claim.incident_date);
                  return (
                    <li key={claim.claim_id}>
                      <button
                        type="button"
                        className={`claim-row ${selected?.claim_id === claim.claim_id ? "active" : ""}`}
                        aria-current={selected?.claim_id === claim.claim_id ? "true" : undefined}
                        disabled={phase === "submitting" || (phase === "cancelling" && !runRef.current.cancellation?.response)}
                        onClick={() => openClaim(claim.claim_id)}
                      >
                        <span className="claim-row-heading">
                          <strong>{claim.claim_id}</strong>
                          <span className={`status-pill status-${statusClass(claim.status)}`}>{formatStatus(claim.status)}</span>
                        </span>
                        <span className="claim-row-type">{claim.product} · {formatStatus(claim.claim_type)}</span>
                        <span className="claim-row-meta">
                          {inr(claim.claimed_amount)}
                          {age != null && ` · Incident ${age}d ago`}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </section>

      <section className="detail-panel" aria-label="Claim review">
        {phase === "loading" && <p className="state-card" role="status">Loading claim…</p>}
        {!selected && phase === "idle" && (
          <div className="empty-state">
            <span className="empty-state-mark" aria-hidden="true">CS</span>
            <p className="eyebrow">Ready for review</p>
            <h2>
              {queueError ? "Queue unavailable"
                : queueLoading ? "Loading claims"
                  : claims.length === 0 ? "No claims to review" : "Select a claim"}
            </h2>
            <p>
              {queueError
                ? "Retry loading the claims queue before opening a review."
                : queueLoading
                  ? "Your claims are being loaded."
                  : claims.length === 0
                    ? "Claims will appear here when they are available to your reviewer session."
                    : "Choose a claim from the queue to inspect its evidence and begin triage."}
            </p>
          </div>
        )}
        {typeof error === "string" && (
          <div className="error-banner" role="alert">
            <strong>Unable to complete this action</strong>
            <p>{error}</p>
          </div>
        )}
        {selected && (
          <>
            <header className="claim-header">
              <div>
                <p className="eyebrow">Claim review · {selected.claim_id}</p>
                <div className="claim-title-line">
                  <h2>{selected.claim_id}</h2>
                  <span className={`status-pill status-${statusClass(selectedStatus)}`}>{formatStatus(selectedStatus)}</span>
                </div>
                <p className="claim-policy">{selected.product} · {formatStatus(selected.claim_type)} · Policy {selected.policy_number}</p>
              </div>
              <div className="claim-actions">
                <button type="button" className="button button-primary" onClick={runTriage}
                  disabled={busy || phase === "awaiting_approval"}>
                  {phase === "running" || phase === "cancelling" ? "Triage in progress" : "Start triage"}
                </button>
                {(phase === "running" || phase === "cancelling") && (
                  <button type="button" className="button button-secondary" onClick={stop} disabled={phase === "cancelling"}>
                    {phase === "cancelling" ? "Stopping…" : "Stop"}
                  </button>
                )}
                {phase === "error" && (
                  <button type="button" className="button button-secondary" onClick={reconnect}>Retry</button>
                )}
              </div>
            </header>

            <div className="claim-facts">
              <div><span>Claimed amount</span><strong>{inr(selected.claimed_amount)}</strong></div>
              <div><span>Incident date</span><strong>{selected.incident_date}</strong></div>
              <div><span>Reported date</span><strong>{selected.reported_date}</strong></div>
              {selected.claim_version != null && (
                <div><span>Claim version</span><strong>v{selected.claim_version}</strong></div>
              )}
            </div>

            <section className="surface-card statement-card">
              <div className="card-heading">
                <div>
                  <p className="eyebrow">Intake</p>
                  <h3>Claimant statement</h3>
                </div>
                <span className="privacy-label">PII-screened</span>
              </div>
              <p className="statement-copy">{selected.claimant_statement}</p>
              <div className="documents-block">
                <span className="section-label">Documents received</span>
                {selected.documents_received.length > 0 ? (
                  <ul className="document-list">
                    {selected.documents_received.map((document) => (
                      <li key={document}><span aria-hidden="true">✓</span>{formatStatus(document)}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="muted-copy">No documents recorded.</p>
                )}
              </div>
            </section>

            {(log.length > 0 || result || approval || busy) && (
              <Workflow
                key={`${selected.claim_id}-${initialStage}-${review?.proposalVersion ?? ""}`}
                initialStage={initialStage}
                stages={[
                  {
                    id: "activity",
                    title: "Agent activity",
                    summary: phase === "running" || phase === "cancelling"
                      ? <span className="activity-indicator">Live</span>
                      : `${log.length} ${log.length === 1 ? "update" : "updates"}`,
                    body: log.length > 0 ? (
                      <ol className="activity-list" tabIndex={0} aria-label="Agent activity timeline">
                        {log.map((line, index) => (
                          <li key={`${line.kind}-${index}`} className={`activity-item activity-${line.kind}`}>
                            <span className="activity-dot" aria-hidden="true" />
                            <span>{line.text}</span>
                          </li>
                        ))}
                      </ol>
                    ) : <p className="muted-copy">Waiting for the first progress update from the triage service.</p>,
                  },
                  {
                    id: "recommendation",
                    title: "Agent recommendation",
                    summary: result
                      ? <span className={`status-pill status-${statusClass(String(result.decision ?? ""))}`}>
                          {formatStatus(String(result.decision ?? "Unavailable"))}
                        </span>
                      : "Waiting for triage",
                    body: result ? (
                      <ol className="section-thread" aria-label="Recommendation details">
                        <li className="thread-entry">
                          <h5>Assessment</h5>
                          <div className="result-meta">
                            <span>Status: {formatStatus(result.status ?? "Unavailable")}</span>
                            {result.claim_version != null && <span>Claim v{result.claim_version}</span>}
                            {result.proposal_version != null && <span>Proposal v{result.proposal_version}</span>}
                            {result.latency_ms != null && <span>{result.latency_ms} ms</span>}
                          </div>
                          {result.rationale && <p className="rationale-copy">{result.rationale}</p>}
                        </li>
                        {result.decision === "COVERED" && result.payout_amount != null && (
                          <li className="thread-entry">
                            <h5>Payout estimate</h5>
                            <div className="payout-summary">
                              <div><span>Recommended payout</span><strong>{inr(result.payout_amount)}</strong></div>
                              <div><span>Claimed amount</span><strong>{inr(selected.claimed_amount)}</strong></div>
                            </div>
                          </li>
                        )}
                        {(result.missing_documents ?? []).length > 0 && (
                          <li className="thread-entry">
                            <h5>Missing documents</h5>
                            <ul className="tag-list">
                              {(result.missing_documents ?? []).map((document) => <li key={document}>{formatStatus(document)}</li>)}
                            </ul>
                          </li>
                        )}
                        {(result.fraud_indicators ?? []).length > 0 && (
                          <li className="thread-entry">
                            <h5>Fraud indicators</h5>
                            <ul className="tag-list tag-list-risk">
                              {(result.fraud_indicators ?? []).map((indicator) => <li key={indicator}>{formatStatus(indicator)}</li>)}
                            </ul>
                          </li>
                        )}
                        {result.primary_clause && (
                          <li className="thread-entry">
                            <h5>Primary clause</h5>
                            <p className="primary-clause">{result.primary_clause}</p>
                          </li>
                        )}
                        {result.citation_snapshots && result.citation_snapshots.length > 0 ? (
                          <li className="thread-entry citations">
                            <h5>Supporting policy wording</h5>
                            {result.citation_snapshots.map((citation) => (
                              <details key={citation.clause_id} className="citation">
                                <summary>
                                  <span>{citation.clause_id}{citation.title ? ` · ${citation.title}` : ""}</span>
                                  <span className="citation-chevron" aria-hidden="true" />
                                </summary>
                                <p>{citation.text}</p>
                                <p className="citation-meta">
                                  Policy {citation.policy_version ?? "unavailable"} · Hash {citation.content_hash ?? "unavailable"} · Score {citation.score}
                                </p>
                              </details>
                            ))}
                          </li>
                        ) : (result.cited_clauses ?? []).length > 0 ? (
                          <li className="thread-entry muted-copy">Cited clauses: {(result.cited_clauses ?? []).join(", ")}</li>
                        ) : null}
                        <li className="thread-entry result-footer">
                          <span>
                            {payoutActionId
                              ? `Decision recorded · simulated payout ${(deliveryState ?? "pending").toLowerCase()}`
                              : result.status === "recorded" || deliveryState
                                ? `Decision recorded · delivery ${(deliveryState ?? "pending").toLowerCase()}`
                                : `status ${result.status ?? "Recommendation ready"}`}
                            {payoutReceipt && ` · receipt ${payoutReceipt}`}
                          </span>
                          <span>{usageLine(result)}</span>
                        </li>
                      </ol>
                    ) : <p className="muted-copy">{busy ? "The agent is preparing a recommendation." : "A recommendation is unavailable for this run."}</p>,
                  },
                  {
                    id: "decision",
                    title: "Decision gate",
                    summary: review ? (
                      <span className="status-pill status-awaiting-approval">
                        {phase === "submitting" ? "Submitting" : "Approval required"}
                      </span>
                    ) : phase === "done" ? "Run finished" : busy ? "Waiting for proposal" : "No pending approval",
                    body: review ? (
                      <ol className="section-thread" aria-label="Decision review steps">
                        <li className="thread-entry approval-summary">
                          <h5>Review the proposal</h5>
                          <p>
                            Proposal v{review.proposalVersion ?? "?"} under review
                            {review.claimVersion != null && ` · claim v${review.claimVersion}`}.
                            {result?.decision ? ` Recommendation: ${formatStatus(result.decision)}` : ""}
                            {result?.payout_amount != null && result.decision === "COVERED"
                              ? ` · payout ${inr(result.payout_amount)}` : ""}
                          </p>
                        </li>
                        <li className="thread-entry">
                          <h5>Add review details</h5>
                          <label className="field" htmlFor="review-note">
                            Note{review.proposalVersion != null ? " (required for edit or rejection)" : ""}
                            <textarea id="review-note" value={note} onChange={(e) => setNote(e.target.value)} rows={3} />
                          </label>
                          <label className="field" htmlFor="payout-override">
                            Payout override (INR, edit only)
                            <input id="payout-override" type="number" value={editAmount} onChange={(e) => setEditAmount(e.target.value)} inputMode="numeric" />
                          </label>
                        </li>
                        <li className="thread-entry">
                          <h5>Record a decision</h5>
                          <div className="decision-actions">
                            <button type="button" className="button button-primary" onClick={() => decide("approve")} disabled={phase === "submitting"}>
                              {phase === "submitting" ? "Submitting…" : "Approve"}
                            </button>
                            <button type="button" className="button button-secondary" onClick={() => decide("edit")} disabled={phase === "submitting"}>
                              Approve with edit
                            </button>
                            <button type="button" className="button button-danger" onClick={() => decide("reject")} disabled={phase === "submitting"}>
                              Reject
                            </button>
                          </div>
                          {typeof error === "object" && error?.kind === "payout-limit" && (
                            <div className="error-banner" role="alert">
                              <strong>Payout exceeds your approval limit</strong>
                              <p>Ask a reviewer with a sufficient payout limit to approve this proposal.</p>
                            </div>
                          )}
                        </li>
                      </ol>
                    ) : <p className="muted-copy">{busy ? "Review controls will appear when a proposal requires approval." : "There is no proposal awaiting approval."}</p>,
                  },
                ]}
              />
            )}

          </>
        )}
      </section>
          </div>
        </main>
      </div>
    </div>
  );
}
