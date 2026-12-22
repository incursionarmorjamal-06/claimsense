export type Decision = "COVERED" | "NOT_COVERED" | "NEEDS_INFO" | "REFER_SIU";

export interface CitationSnapshot {
  clause_id: string;
  policy_version: string | null;
  content_hash: string | null;
  title: string;
  text: string;
  score: number;
}

export interface TriageResult {
  claim_id: string;
  claim_version?: number | null;
  run_id?: string | null;
  thread_id: string;
  proposal_version?: number | null;
  decision: Decision | string;
  payout_amount: number;
  primary_clause: string;
  cited_clauses: string[];
  citation_snapshots?: CitationSnapshot[];
  missing_documents: string[];
  fraud_indicators: string[];
  rationale: string;
  status: string;
  stop_reason: string | null;
  tokens: number | null;
  cost_usd: number | null;
  usage_status: "offline" | "measured" | "unknown";
  latency_ms?: number;
  action_id?: string | null;
  delivery_state?: string | null;
}

export interface ClaimSummary {
  claim_id: string;
  product: string;
  claim_type: string;
  claimed_amount: number;
  incident_date: string;
  reported_date: string;
  status: string;
  claim_version?: number | null;
}

export interface ClaimDetail extends ClaimSummary {
  latest_run?: { thread_id: string; request_key: string } | null;
  policy_number: string;
  documents_received: string[];
  claimant_statement: string;
  vehicle?: Record<string, unknown>;
  estimate?: { parts?: number; labour?: number } | Record<string, unknown>;
  items?: { item?: string; category?: string; amount?: number }[];
  trip?: Record<string, unknown>;
  policy?: Record<string, unknown>;
}

export interface StreamEvent {
  id: string;
  event: string;
  data: Record<string, unknown>;
}

export interface ReplaySnapshot {
  thread_id: string;
  watermark: number;
  events: { seq: number; event: string; data: StreamEvent["data"] }[];
}

export interface ApprovalInput {
  choice: "approve" | "edit" | "reject";
  expectedClaimVersion: number;
  expectedProposalVersion: number;
  note?: string;
  payoutOverride?: number | null;
}

export interface StreamResult {
  cursor: string;
  threadId: string | null;
  runId: string | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public code?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const API = "/api";
const TOKEN_KEY = "claimsense_access_token";
const REVIEWER_KEY = "claimsense_reviewer_id";
const ROLE_KEY = "claimsense_role";
export const SESSION_EXPIRED_EVENT = "claimsense:session-expired";
const TERMINAL_EVENTS = new Set(["done", "error", "approval_required"]);
const MAX_ATTEMPTS = 5;
const RETRY_DELAY_MS = 300;

// ----------------------------- SSE parsing -----------------------------

export interface SseFrame {
  id: string | null;
  event: string;
  data: string;
}

/** Incremental SSE parser. Handles arbitrary byte boundaries, CRLF/CR/LF
 *  line endings, comment lines, and multi-line data fields. */
export function createSseParser(onFrame: (frame: SseFrame) => void) {
  const decoder = new TextDecoder();
  let buffer = "";
  let dataLines: string[] = [];
  let eventType = "message";
  let eventId: string | null = null;
  let hasData = false;

  const dispatch = () => {
    if (hasData) onFrame({ id: eventId, event: eventType, data: dataLines.join("\n") });
    dataLines = [];
    eventType = "message";
    eventId = null;
    hasData = false;
  };

  const processLine = (line: string) => {
    if (line === "") return dispatch();
    if (line.startsWith(":")) return; // comment / heartbeat
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") {
      dataLines.push(value);
      hasData = true;
    } else if (field === "event") {
      eventType = value;
    } else if (field === "id" && !value.includes("\u0000")) {
      eventId = value;
    }
    // retry and unknown fields are ignored
  };

  const drainLines = (final: boolean) => {
    for (;;) {
      let end = -1;
      let width = 1;
      for (let i = 0; i < buffer.length; i++) {
        const ch = buffer[i];
        if (ch === "\n") { end = i; width = 1; break; }
        if (ch === "\r") {
          if (i + 1 < buffer.length) { end = i; width = buffer[i + 1] === "\n" ? 2 : 1; }
          break; // trailing "\r" may be half of a split CRLF; wait for more input
        }
      }
      if (end === -1) break;
      processLine(buffer.slice(0, end));
      buffer = buffer.slice(end + width);
    }
    if (final && buffer.length > 0) {
      processLine(buffer.replace(/\r$/, ""));
      buffer = "";
    }
  };

  return {
    push(chunk: Uint8Array | string) {
      buffer += typeof chunk === "string" ? chunk : decoder.decode(chunk, { stream: true });
      drainLines(false);
    },
    end() {
      decoder.decode();
      drainLines(true);
      // Per the SSE spec, a pending event without its terminating blank line
      // is discarded at end of stream.
    },
  };
}

// ----------------------------- cursors -----------------------------

function splitCursor(id: string): { owner: string; seq: number } | null {
  const dot = id.lastIndexOf(".");
  if (dot <= 0) return null;
  const seq = Number(id.slice(dot + 1));
  if (!Number.isSafeInteger(seq) || seq < 0) return null;
  return { owner: id.slice(0, dot), seq };
}

// ----------------------------- HTTP helpers -----------------------------

async function readError(res: Response, authenticatedRequest = false): Promise<ApiError> {
  let code: string | undefined;
  let message = `request failed: ${res.status}`;
  try {
    const body = await res.json();
    if (body && typeof body === "object") {
      if (typeof body.code === "string") code = body.code;
      if (typeof body.message === "string") message = body.message;
      else if (typeof body.detail === "string") message = body.detail;
    }
  } catch {
    // non-JSON error body; keep status-based message
  }
  if (authenticatedRequest && res.status === 401) {
    clearSession();
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
  }
  return res.status === 409
    ? new ApiError(409, message, code ?? "conflict")
    : new ApiError(res.status, message, code);
}

interface ConsumeState {
  cursor: string;
  threadId: string | null;
  runId: string | null;
  needsSnapshot: boolean;
}

class SnapshotRequired extends Error {}

/** Read an SSE response body to completion, delivering parsed events. */
async function consumeStream(
  res: Response,
  claimId: string,
  state: ConsumeState,
  onEvent: (ev: StreamEvent) => void,
): Promise<boolean> {
  if (!res.body) throw new ApiError(res.status, "empty response body");
  let finished = false;
  const parser = createSseParser((frame) => {
    if (!frame.id) return;
    const next = splitCursor(frame.id);
    const previous = splitCursor(state.cursor);
    const snapshot = frame.event === "snapshot";
    if (!snapshot && (frame.id === state.cursor ||
        (next && previous && next.owner === previous.owner && next.seq <= previous.seq))) return;
    let data: Record<string, unknown>;
    try {
      data = JSON.parse(frame.data);
    } catch {
      return; // malformed frame; skip rather than corrupt state
    }
    if (typeof data.claim_id === "string" && data.claim_id !== claimId) return;
    if (typeof data.thread_id === "string" && state.threadId && state.threadId !== data.thread_id) return;
    if (typeof data.thread_id === "string") state.threadId = data.thread_id;
    if (next && next.owner !== claimId && next.owner !== state.threadId) return;
    if (!snapshot && (state.needsSnapshot ||
        (next && previous && next.owner === previous.owner && next.seq > previous.seq + 1))) {
      state.needsSnapshot = true;
      throw new SnapshotRequired();
    }
    state.cursor = frame.id;
    state.needsSnapshot = false;
    if (typeof data.run_id === "string") state.runId = data.run_id;
    const historyEnd: unknown = snapshot && Array.isArray(data.events) ? data.events.at(-1) : null;
    const historyEvent = historyEnd && typeof historyEnd === "object" && "event" in historyEnd
      ? historyEnd.event : null;
    if (TERMINAL_EVENTS.has(frame.event) ||
        (typeof historyEvent === "string" && TERMINAL_EVENTS.has(historyEvent)) ||
        (snapshot && ["awaiting_approval", "done", "error"].includes(String(data.phase)))) {
      finished = true;
    }
    onEvent({ id: frame.id, event: frame.event, data });
  });
  const reader = res.body.getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.push(value);
    }
    parser.end();
  } catch (error) {
    if (finished && !(error instanceof SnapshotRequired)) return true;
    throw error;
  } finally {
    reader.cancel().catch(() => {});
  }
  return finished;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

interface StreamOptions {
  claimId: string;
  reviewerId: string;
  idempotencyKey: string;
  /** Initial request: POST path + optional JSON body. */
  path: string;
  body?: unknown;
  /** Set once the run's thread is known; reconnects then use the read route. */
  state: ConsumeState;
  onEvent: (ev: StreamEvent) => void;
  signal?: AbortSignal;
  /** Read-route streams end when the journal is fully replayed (the run is
   *  paused or finished), so a clean EOF is terminal. Command streams keep
   *  reconnecting because the server owns execution independently. */
  eofTerminal?: boolean;
}

/**
 * Open a command stream and keep it alive across transport drops.
 * Before the thread id is known, retries reuse the same idempotency key so the
 * server returns the same run. Afterwards, reconnects go through the read-only
 * events route with Last-Event-ID; the server answers an authorized snapshot
 * when the cursor is missing or stale.
 */
async function streamWithReconnect(opts: StreamOptions): Promise<StreamResult> {
  const { claimId, reviewerId, idempotencyKey, path, body, state, onEvent, signal, eofTerminal } = opts;
  for (let attempt = 0; attempt < MAX_ATTEMPTS; attempt++) {
    if (attempt > 0) await sleep(RETRY_DELAY_MS * attempt);
    const useReadRoute = state.threadId !== null;
    const url = useReadRoute
      ? `${API}/claims/${encodeURIComponent(claimId)}/events?thread_id=${encodeURIComponent(state.threadId!)}`
      : `${API}${path}`;
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
      ...requesterHeaders(reviewerId),
    };
    if (state.cursor && !state.needsSnapshot) headers["Last-Event-ID"] = state.cursor;
    headers["Idempotency-Key"] = idempotencyKey;
    if (!useReadRoute) headers["Content-Type"] = "application/json";
    let res: Response;
    try {
      res = await fetch(url, {
        method: useReadRoute ? "GET" : "POST",
        headers,
        body: !useReadRoute && body !== undefined ? JSON.stringify(body) : undefined,
        signal,
      });
    } catch (error) {
      if (signal?.aborted) throw error;
      continue; // transport failure: retry or reconnect
    }
    if (!res.ok) throw await readError(res, true);
    let finished = false;
    try {
      finished = await consumeStream(res, claimId, state, onEvent);
    } catch (error) {
      if (signal?.aborted) throw error;
      if (error instanceof ApiError) throw error;
      continue; // stream broke mid-flight: reconnect from the last applied cursor
    }
    if (!state.needsSnapshot && (finished || eofTerminal)) {
      return { cursor: state.cursor, threadId: state.threadId, runId: state.runId };
    }
    // Clean EOF without a terminal event on a command stream: loop reconnects
    // from the cursor while the server-owned run may still be executing.
  }
  throw new ApiError(0, "The stream ended before the run reached a terminal state.");
}

function newState(after = ""): ConsumeState {
  return { cursor: after, threadId: null, runId: null, needsSnapshot: false };
}

// ----------------------------- endpoints -----------------------------

export type AppRole = "reviewer" | "leader" | "dev" | "admin";
export type WorkspaceView = "claims" | "roi" | "dev" | "admin";

export interface LoginResult {
  access_token: string;
  reviewer_id: string;
  organization: string;
  role: AppRole;
}

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function getStoredReviewer(): string | null {
  return localStorage.getItem(REVIEWER_KEY);
}

export function getStoredRole(): AppRole | null {
  const role = localStorage.getItem(ROLE_KEY);
  return role === "reviewer" || role === "leader" || role === "dev" || role === "admin"
    ? role
    : null;
}

export function clearSession(): void {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(REVIEWER_KEY);
  localStorage.removeItem(ROLE_KEY);
}

export async function login(reviewerId: string, password: string): Promise<LoginResult> {
  const r = await fetch(`${API}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reviewer_id: reviewerId, password }),
  });
  if (!r.ok) throw await readError(r);
  const result = await r.json() as LoginResult;
  localStorage.setItem(TOKEN_KEY, result.access_token);
  localStorage.setItem(REVIEWER_KEY, result.reviewer_id);
  localStorage.setItem(ROLE_KEY, result.role);
  return result;
}

function requesterHeaders(reviewerId: string): Record<string, string> {
  const headers: Record<string, string> = { "X-Reviewer-ID": reviewerId };
  const token = getStoredToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

export async function getAutoTriage(reviewerId: string, signal: AbortSignal): Promise<{
  enabled: boolean; available: boolean;
}> {
  const response = await fetch(`${API}/auto-triage`, {
    headers: requesterHeaders(reviewerId), signal,
  });
  if (!response.ok) throw await readError(response, true);
  return response.json();
}

export async function setAutoTriage(reviewerId: string, enabled: boolean, signal: AbortSignal): Promise<void> {
  const response = await fetch(`${API}/auto-triage`, {
    method: "POST",
    headers: { ...requesterHeaders(reviewerId), "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
    signal,
  });
  if (!response.ok) throw await readError(response, true);
}

export async function listClaims(reviewerId: string): Promise<ClaimSummary[]> {
  const r = await fetch(`${API}/claims`, { headers: requesterHeaders(reviewerId) });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function getPayoutStatus(
  claimId: string, actionId: string, reviewerId: string, signal: AbortSignal,
): Promise<{ delivery_state: string; receipt: string | null }> {
  const response = await fetch(
    `${API}/claims/${encodeURIComponent(claimId)}/payouts/${encodeURIComponent(actionId)}`,
    { headers: requesterHeaders(reviewerId), signal },
  );
  if (!response.ok) throw await readError(response);
  return response.json();
}

export async function getClaim(id: string, reviewerId: string): Promise<ClaimDetail> {
  const r = await fetch(`${API}/claims/${encodeURIComponent(id)}`, {
    headers: requesterHeaders(reviewerId),
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export function startTriage(
  claimId: string,
  reviewerId: string,
  idempotencyKey: string,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<StreamResult> {
  return streamWithReconnect({
    claimId, reviewerId, idempotencyKey,
    path: `/claims/${encodeURIComponent(claimId)}/triage`,
    state: newState(), onEvent, signal,
  });
}

/** Read-only reconnect. With an empty cursor the server returns an authorized
 *  snapshot followed by live events above its watermark. */
export function streamClaimEvents(
  claimId: string,
  threadId: string,
  reviewerId: string,
  idempotencyKey: string,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
  after = "",
): Promise<StreamResult> {
  const state = newState(after);
  state.threadId = threadId;
  return streamWithReconnect({
    claimId, reviewerId, idempotencyKey,
    path: "", state, onEvent, signal, eofTerminal: true,
  });
}

export function submitApproval(
  threadId: string,
  claimId: string,
  reviewerId: string,
  idempotencyKey: string,
  input: ApprovalInput,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
  after = "",
): Promise<StreamResult> {
  const body: Record<string, unknown> = {
    reviewer_id: reviewerId,
    choice: input.choice,
    expected_claim_version: input.expectedClaimVersion,
    expected_proposal_version: input.expectedProposalVersion,
  };
  if (input.note) body.note = input.note;
  if (input.choice === "edit" && input.payoutOverride != null) {
    body.payout_override = input.payoutOverride;
  }
  return streamWithReconnect({
    claimId, reviewerId, idempotencyKey,
    path: `/approvals/${encodeURIComponent(threadId)}`,
    body, state: newState(after), onEvent, signal,
  });
}

/** Explicit stop: ask the server to fence the run, then keep reading until it
 *  reports a terminal state. */
export async function cancelRun(
  runId: string,
  reviewerId: string,
  idempotencyKey: string,
): Promise<void> {
  const r = await fetch(`${API}/runs/${encodeURIComponent(runId)}/cancel`, {
    method: "POST",
    headers: {
      ...requesterHeaders(reviewerId),
      "Idempotency-Key": idempotencyKey,
      Accept: "application/json",
    },
  });
  if (!r.ok) throw await readError(r, true);
}

// ----------------------------- role dashboards -----------------------------

export interface AdminUser {
  reviewer_id: string;
  organization: string;
  role: AppRole;
  enabled: boolean;
  claim_ids: string[];
  action_kinds: string[];
  payout_limit: number;
  updated_at: string;
}

export interface AdminUserInput {
  reviewer_id?: string;
  password?: string;
  organization?: string;
  role?: AppRole;
  enabled?: boolean;
  claim_ids?: string[];
  action_kinds?: string[];
  payout_limit?: number;
}

export interface RoiDashboard {
  generated_at: string;
  queue: {
    total_open: number;
    claimed_amount_total: number;
    by_status: Record<string, number>;
    oldest_open_days: number | null;
  };
  outcomes: {
    total: number;
    by_decision: Record<string, number>;
    payout_amount_total: number;
    last_recorded_at: string | null;
  };
  approvals: Record<string, number>;
  payouts: Record<string, { count: number; amount_total: number; avg_attempts: number }>;
  cost: {
    assessed_runs: number;
    runs_with_cost: number;
    total_tokens: number;
    total_cost_usd: number;
    avg_cost_usd: number | null;
    avg_latency_ms: number | null;
  };
}

export interface DiagnosticsRun {
  claim_id: string;
  thread_id: string;
  active: boolean;
  event_count: number;
  latest_event: { seq: number; event: string; payload: Record<string, unknown> } | null;
  events_tail: { seq: number; event: string; payload: Record<string, unknown> }[];
  proposals: Record<string, unknown>[];
  approvals: Record<string, unknown>[];
  outcomes: Record<string, unknown>[];
  payouts: Record<string, unknown>[];
}

export interface ClaimDiagnostics {
  claim: { claim_id: string; claim_version: string; status: string } | null;
  runs: DiagnosticsRun[];
  generated_at: string;
}

export interface RunDiagnostics extends DiagnosticsRun {
  generated_at: string;
}

export interface StuckDiagnostics {
  runs: {
    claim_id: string;
    thread_id: string;
    last_seq: number;
    last_event: string;
    last_payload: Record<string, unknown>;
    active: boolean;
    reasons: string[];
  }[];
  payouts: {
    action_id: string;
    claim_id: string;
    delivery_state: string;
    attempt_count: number;
    next_attempt_at: string | null;
    receipt: string | null;
  }[];
  generated_at: string;
}

export async function listUsers(reviewerId: string): Promise<AdminUser[]> {
  const r = await fetch(`${API}/admin/users`, { headers: requesterHeaders(reviewerId) });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function createUser(reviewerId: string, input: AdminUserInput): Promise<AdminUser> {
  const r = await fetch(`${API}/admin/users`, {
    method: "POST",
    headers: { ...requesterHeaders(reviewerId), "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function updateUser(
  reviewerId: string,
  targetReviewerId: string,
  patch: AdminUserInput,
): Promise<AdminUser> {
  const r = await fetch(`${API}/admin/users/${encodeURIComponent(targetReviewerId)}`, {
    method: "PATCH",
    headers: { ...requesterHeaders(reviewerId), "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function getRoiDashboard(reviewerId: string): Promise<RoiDashboard> {
  const r = await fetch(`${API}/leader/roi`, { headers: requesterHeaders(reviewerId) });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function getClaimDiagnostics(reviewerId: string, claimId: string): Promise<ClaimDiagnostics> {
  const r = await fetch(`${API}/dev/diagnostics/claims/${encodeURIComponent(claimId)}`, {
    headers: requesterHeaders(reviewerId),
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function getRunDiagnostics(reviewerId: string, threadId: string): Promise<RunDiagnostics> {
  const r = await fetch(`${API}/dev/diagnostics/runs/${encodeURIComponent(threadId)}`, {
    headers: requesterHeaders(reviewerId),
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function getStuckDiagnostics(reviewerId: string): Promise<StuckDiagnostics> {
  const r = await fetch(`${API}/dev/diagnostics/stuck`, { headers: requesterHeaders(reviewerId) });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export interface McpTool {
  name: string;
  description: string | null;
  input_schema: Record<string, unknown>;
  output_schema: Record<string, unknown> | null;
  runnable: boolean;
}

export async function listMcpTools(reviewerId: string, signal: AbortSignal): Promise<McpTool[]> {
  const r = await fetch(`${API}/dev/mcp/tools`, {
    headers: requesterHeaders(reviewerId),
    signal,
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}

export async function runMcpTool(
  reviewerId: string, tool: string, args: Record<string, unknown>,
): Promise<{ result: unknown }> {
  const r = await fetch(`${API}/dev/mcp/tools/${encodeURIComponent(tool)}/run`, {
    method: "POST",
    headers: { ...requesterHeaders(reviewerId), "Content-Type": "application/json" },
    body: JSON.stringify({ arguments: args }),
  });
  if (!r.ok) throw await readError(r, true);
  return r.json();
}
