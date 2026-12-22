const API = "/api";
let reviewer = "";
let token = "";

export async function login(reviewerId: string, password: string): Promise<void> {
  const response = await fetch(`${API}/auth/login`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reviewer_id: reviewerId, password }),
  });
  if (!response.ok) throw await readError(response);
  const result = await response.json();
  reviewer = result.reviewer_id;
  token = result.access_token;
}

function authHeaders(): Record<string, string> {
  return { "X-Reviewer-ID": reviewer, Authorization: `Bearer ${token}` };
}

export interface IntakePayload {
  product: "MOTOR" | "HOME" | "TRAVEL";
  claim_type: string;
  incident_date: string;
  reported_date: string;
  claimed_amount: number;
  claimant_statement: string;
  documents_received?: string[];
  estimate?: { parts: number; labour: number };
  vehicle_age_years?: number;
  trip_destination?: string;
  baggage_delay_hours?: number;
}

export interface IntakeResult {
  claim_id: string;
  policy_number: string;
  customer_id: string;
  product: string;
  status: string;
}

export interface TriageResult {
  claim_id?: string;
  decision?: string;
  payout_amount?: number;
  primary_clause?: string;
  cited_clauses?: string[];
  missing_documents?: string[];
  fraud_indicators?: string[];
  rationale?: string;
  status?: string;
  stop_reason?: string | null;
  latency_ms?: number;
  tokens?: number | null;
  cost_usd?: number | null;
}

export interface StreamEvent {
  id: string;
  event: string;
  data: Record<string, unknown>;
}

async function readError(r: Response): Promise<Error> {
  let detail = `HTTP ${r.status}`;
  try {
    const body = await r.json();
    if (typeof body?.detail === "string") detail = body.detail;
  } catch { /* ignore */ }
  return new Error(detail);
}

export interface ClaimStatus {
  claim_id: string;
  outcome: {
    decision?: string;
    payout_amount?: number;
    primary_clause?: string;
    rationale?: string;
    recorded_at?: string | null;
  } | null;
  payouts: {
    action_id: string;
    amount: number;
    delivery_state: string;
    receipt: string | null;
  }[];
}

export async function getClaimStatus(claimId: string): Promise<ClaimStatus> {
  const r = await fetch(`${API}/intake/claims/${encodeURIComponent(claimId)}/status`, {
    headers: authHeaders(),
  });
  if (!r.ok) throw await readError(r);
  return r.json();
}

export async function createClaim(payload: IntakePayload): Promise<IntakeResult> {
  const r = await fetch(`${API}/intake/claims`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await readError(r);
  return r.json();
}

interface SseFrame {
  id: string;
  event: string;
  data: string;
}

function parseSseChunk(buffer: string, onFrame: (f: SseFrame) => void): string {
  let rest = buffer;
  let idx: number;
  while ((idx = rest.indexOf("\n\n")) >= 0) {
    const block = rest.slice(0, idx);
    rest = rest.slice(idx + 2);
    let id = "";
    let event = "message";
    const dataLines: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("id:")) id = line.slice(3).trim();
      else if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
    }
    if (dataLines.length) onFrame({ id, event, data: dataLines.join("\n") });
  }
  return rest;
}

/** Start triage and stream events until the run reaches a terminal event. */
export async function streamTriage(
  claimId: string,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const r = await fetch(`${API}/claims/${encodeURIComponent(claimId)}/triage`, {
    method: "POST",
    headers: {
      ...authHeaders(),
      "Idempotency-Key": crypto.randomUUID(),
    },
    signal,
  });
  if (!r.ok || !r.body) throw await readError(r);

  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  const terminal = new Set(["done", "error"]);
  let finished = false;
  let buffer = "";
  while (!finished) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    buffer = parseSseChunk(buffer, (frame) => {
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(frame.data);
      } catch { /* keep empty */ }
      if (terminal.has(frame.event)) finished = true;
      onEvent({ id: frame.id, event: frame.event, data });
    });
  }
  try {
    await reader.cancel();
  } catch { /* stream already closed */ }
}
