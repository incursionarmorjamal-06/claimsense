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
  tokens: number | null;
  cost_usd: number | null;
  usage_status: "offline" | "measured" | "unknown";
  latency_ms: number;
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

/** Read a stream and reconnect by cursor if the transport drops. */
async function streamEvents(
  url: string,
  body: unknown | null,
  requestKey: string,
  claimId: string,
  onEvent: (ev: StreamEvent) => void,
  signal?: AbortSignal,
  threadId?: string,
  after = "",
  reviewerId?: string,
): Promise<void> {
  let cursor = after;
  for (let attempt = 0; attempt < 3; attempt++) {
    const reconnect = attempt > 0 && !!threadId;
    if (attempt > 0 && !reconnect && body) throw new Error("Review status unavailable");
    let finished = false;
    try {
      const res = await fetch(reconnect ? `${API}/claims/${claimId}/events/${threadId}` : url, {
        method: reconnect ? "GET" : "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream",
          "Idempotency-Key": requestKey,
          ...(reviewerId ? { "X-Reviewer-ID": reviewerId } : {}),
          ...(cursor ? { "Last-Event-ID": cursor } : {}) },
        body: !reconnect && body ? JSON.stringify(body) : undefined,
        signal,
      });
      if (!res.ok || !res.body) {
        const error = new Error(`request failed: ${res.status}`);
        if (res.status >= 400 && res.status < 500) throw Object.assign(error, { permanent: true });
        throw error;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          const fields = new Map(frame.split("\n").map((line) => {
            const separator = line.indexOf(":");
            return [line.slice(0, separator), line.slice(separator + 1).trim()];
          }));
          const payload = fields.get("data");
          const id = fields.get("id") ?? "";
          const event = fields.get("event") ?? "message";
          if (!payload || !id || (id === cursor && event !== "snapshot")) continue;
          const data = JSON.parse(payload);
          cursor = id;
          threadId = id.split(".")[0];
          const lastEvent = event === "snapshot"
            ? (data as ReplaySnapshot).events.at(-1)?.event
            : event;
          finished = ["done", "error", "approval_required"].includes(lastEvent ?? "");
          onEvent({ id, event, data });
        }
      }
      if (finished) return;
    } catch (error) {
      if (signal?.aborted || (error instanceof Error && "permanent" in error)) throw error;
      if (finished) return;
    }
  }
  throw new Error("The stream ended before triage finished.");
}

export function startTriage(claimId: string, requestKey: string,
                            onEvent: (ev: StreamEvent) => void, signal?: AbortSignal) {
  return streamEvents(`${API}/claims/${claimId}/triage`, null, requestKey, claimId, onEvent, signal);
}

export function submitApproval(threadId: string, claimId: string, requestKey: string, payload: {
  approve: boolean; reviewer: string; proposal_version: string; claim_version: string; note?: string; payout_override?: number | null;
}, onEvent: (ev: StreamEvent) => void, signal?: AbortSignal, after?: string) {
  return streamEvents(`${API}/approvals/${threadId}`, payload, requestKey, claimId, onEvent, signal, threadId, after, payload.reviewer);
}
