export type Decision = "COVERED" | "NOT_COVERED" | "NEEDS_INFO" | "REFER_SIU";

export interface ClaimSummary {
  claim_id: string;
  product: string;
  claim_type: string;
  claimed_amount: number;
  incident_date: string;
  reported_date: string;
  status: string;
}

export interface ClaimDetail extends ClaimSummary {
  policy_number: string;
  customer_id: string;
  documents_received: string[];
  claimant_statement: string;
  vehicle?: Record<string, unknown>;
  estimate?: { parts: number; labour: number };
  items?: { item: string; category: string; amount: number }[];
  trip?: Record<string, unknown>;
  policy?: Record<string, unknown>;
}

export interface TriageResult {
  claim_id: string;
  decision: Decision;
  payout_amount: number;
  primary_clause: string;
  cited_clauses: string[];
  missing_documents: string[];
  fraud_indicators: string[];
  rationale: string;
  status: string;
  stop_reason: string | null;
  thread_id: string;
  tokens: number;
  cost_usd: number;
  latency_ms: number;
}

export interface StreamEvent {
  event: string;
  data: Record<string, unknown>;
}

const API = "/api";

export async function listClaims(): Promise<ClaimSummary[]> {
  const r = await fetch(`${API}/claims`);
  if (!r.ok) throw new Error(`GET /claims failed: ${r.status}`);
  return r.json();
}

export async function getClaim(id: string): Promise<ClaimDetail> {
  const r = await fetch(`${API}/claims/${id}`);
  if (!r.ok) throw new Error(`GET /claims/${id} failed: ${r.status}`);
  return r.json();
}

/** Stream SSE events from an endpoint; calls onEvent per event. */
export async function streamEvents(
  url: string,
  body: unknown | null,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  if (!res.ok || !res.body) throw new Error(`request failed: ${res.status}`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const blocks = buf.split("\n\n");
    buf = blocks.pop() ?? "";
    for (const block of blocks) {
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (data) {
        try { onEvent({ event, data: JSON.parse(data) }); } catch { /* ignore */ }
      }
    }
  }
}

export function startTriage(claimId: string, onEvent: (ev: StreamEvent) => void, signal?: AbortSignal) {
  return streamEvents(`${API}/claims/${claimId}/triage`, null, onEvent, signal);
}

export function submitApproval(threadId: string, payload: {
  approve: boolean; reviewer: string; note?: string; payout_override?: number | null;
}, onEvent: (ev: StreamEvent) => void, signal?: AbortSignal) {
  return streamEvents(`${API}/approvals/${threadId}`, payload, onEvent, signal);
}
