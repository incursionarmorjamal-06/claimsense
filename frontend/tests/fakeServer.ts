import { vi } from "vitest";

export interface RecordedCall {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: string | null;
}

/** Serialize one SSE frame. Multi-line payloads become multiple data: lines. */
export function sseFrame(id: string | null, event: string, data: unknown): string {
  const lines: string[] = [];
  if (id != null) lines.push(`id: ${id}`);
  lines.push(`event: ${event}`);
  const payload = typeof data === "string" ? data : JSON.stringify(data);
  for (const line of payload.split("\n")) lines.push(`data: ${line}`);
  return lines.join("\n") + "\n\n";
}

export function sseComment(text = "heartbeat"): string {
  return `: ${text}\n\n`;
}

/** A response body the test can feed chunk by chunk. */
export class FakeStream {
  private controller!: ReadableStreamDefaultController<Uint8Array>;
  readonly stream = new ReadableStream<Uint8Array>({
    start: (c) => { this.controller = c; },
  });
  push(text: string | Uint8Array) {
    this.controller.enqueue(typeof text === "string" ? new TextEncoder().encode(text) : text);
  }
  close() { this.controller.close(); }
  fail(err = new Error("network drop")) { this.controller.error(err); }
}

export function sseResponse(stream: FakeStream, status = 200): Response {
  return new Response(stream.stream, {
    status,
    headers: { "Content-Type": "text/event-stream" },
  });
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export type FetchHandler = (
  url: string,
  init: RequestInit | undefined,
  call: RecordedCall,
) => Response | Promise<Response>;

/** Install a fetch mock that records every call. */
export function mockFetch(handler: FetchHandler) {
  const calls: RecordedCall[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const headers: Record<string, string> = {};
    const raw = init?.headers;
    if (raw instanceof Headers) raw.forEach((v, k) => { headers[k] = v; });
    else if (raw) Object.assign(headers, raw as Record<string, string>);
    const call: RecordedCall = {
      url, method: init?.method ?? "GET", headers,
      body: typeof init?.body === "string" ? init.body : null,
    };
    calls.push(call);
    return handler(url, init, call);
  });
  vi.stubGlobal("fetch", fn);
  return { calls, fn };
}

export const claimSummary = {
  claim_id: "C1", product: "TRAVEL", claim_type: "baggage_delay",
  claimed_amount: 20000, incident_date: "2026-12-01", reported_date: "2026-12-02",
  status: "open", claim_version: 7,
};

export const claimDetail = {
  ...claimSummary,
  policy_number: "POL-1",
  documents_received: ["airline_pir"],
  claimant_statement: "My checked bag arrived twelve hours late.",
};

export function triageResultData(overrides: Record<string, unknown> = {}) {
  return {
    claim_id: "C1", claim_version: 7, run_id: "r1", thread_id: "t1",
    proposal_version: 2, decision: "COVERED", payout_amount: 5000,
    primary_clause: "TRAVEL-2.2", cited_clauses: ["TRAVEL-2.2"],
    citation_snapshots: [{
      clause_id: "TRAVEL-2.2", policy_version: "T1", content_hash: "h22",
      title: "Baggage delay", text: "Pay INR 5,000 for delays of 12 hours or more.", score: 1,
    }],
    missing_documents: [], fraud_indicators: [],
    rationale: "The 12-hour delay qualifies for the fixed benefit.",
    status: "awaiting_approval", stop_reason: null, tokens: 120,
    cost_usd: 0.0042, usage_status: "measured", latency_ms: 80,
    ...overrides,
  };
}

export const statusFrame = (seq = 1, node = "assess") =>
  sseFrame(`C1.${seq}`, "status", { claim_id: "C1", thread_id: "t1", run_id: "r1", node, message: `${node} running` });
export const decisionFrame = (seq = 2) => sseFrame(`C1.${seq}`, "decision", triageResultData());
export const approvalFrame = (seq = 3, proposalVersion = 2) =>
  sseFrame(`C1.${seq}`, "approval_required", {
    claim_id: "C1", claim_version: 7, run_id: "r1", thread_id: "t1",
    proposal_version: proposalVersion, sequence: seq,
  });
export const doneFrame = (seq = 4, overrides: Record<string, unknown> = {}) =>
  sseFrame(`C1.${seq}`, "done", {
    claim_id: "C1", claim_version: 7, run_id: "r1", thread_id: "t1",
    proposal_version: 2, sequence: seq, status: "recorded", action_id: "a1",
    delivery_state: "PENDING", tokens: 120, cost_usd: 0.0042, usage_status: "measured",
    ...overrides,
  });
