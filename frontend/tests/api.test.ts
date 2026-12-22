import { describe, expect, it, vi } from "vitest";
import { createSseParser, streamClaimEvents, submitApproval, type SseFrame } from "../src/api";
import {
  FakeStream, doneFrame, mockFetch, sseComment,
  sseFrame, sseResponse, statusFrame,
} from "./fakeServer";

function collect() {
  const frames: SseFrame[] = [];
  const parser = createSseParser((f) => frames.push(f));
  return { frames, parser };
}

describe("SSE parser", () => {
  it("reassembles frames split across arbitrary byte boundaries", () => {
    const wire = statusFrame(1) + sseComment() + doneFrame(2);
    const bytes = new TextEncoder().encode(wire);
    const { frames, parser } = collect();
    // Feed one byte at a time: every frame boundary and multibyte char is split.
    for (const b of bytes) parser.push(new Uint8Array([b]));
    parser.end();
    expect(frames.map((f) => f.event)).toEqual(["status", "done"]);
    expect(frames[0].id).toBe("C1.1");
    expect(JSON.parse(frames[1].data).delivery_state).toBe("PENDING");
  });

  it("ignores comments and handles CRLF plus multi-line data", () => {
    const { frames, parser } = collect();
    parser.push(": heartbeat\r\n\r\n");
    parser.push('id: C1.9\r\nevent: decision\r\ndata: {"a":1,\r\ndata: "b":2}\r\n\r\n');
    parser.push(": trailing comment without blank line\n");
    parser.end();
    expect(frames).toHaveLength(1);
    expect(frames[0].event).toBe("decision");
    expect(frames[0].data).toBe('{"a":1,\n"b":2}');
  });

  it("discards a pending event that never gets its blank line", () => {
    const { frames, parser } = collect();
    parser.push("event: done\ndata: {}");
    parser.end();
    expect(frames).toHaveLength(0);
  });
});

describe("streamClaimEvents", () => {
  it("refreshes from an authorized snapshot when the journal skips a sequence", async () => {
    const first = new FakeStream();
    const second = new FakeStream();
    let count = 0;
    const { calls } = mockFetch(() => sseResponse(count++ === 0 ? first : second));
    const seen: string[] = [];
    const result = streamClaimEvents("C1", "t1", "reviewer-1", "k1",
      (ev) => seen.push(ev.id), undefined, "C1.1");

    first.push(doneFrame(3));
    first.close();
    await vi.waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0].headers["Last-Event-ID"]).toBe("C1.1");
    expect(calls[1].headers["Last-Event-ID"]).toBeUndefined();
    expect(seen).toEqual([]);

    second.push(sseFrame("C1.8", "snapshot", {
      claim_id: "C1", thread_id: "t1", run_id: "r1", phase: "running",
    }));
    second.push(doneFrame(9));
    second.close();
    await expect(result).resolves.toMatchObject({ cursor: "C1.9" });
    expect(seen).toEqual(["C1.8", "C1.9"]);
  });

  it("reconnects through the read route with Last-Event-ID and drops duplicates", async () => {
    const first = new FakeStream();
    const second = new FakeStream();
    let eventsCalls = 0;
    const { calls } = mockFetch((url) => {
      if (url.includes("/events")) {
        eventsCalls += 1;
        return sseResponse(eventsCalls === 1 ? first : second);
      }
      return sseResponse(first);
    });

    const seen: string[] = [];
    const done = streamClaimEvents("C1", "t1", "reviewer-1", "k1",
      (ev) => seen.push(`${ev.id}:${ev.event}`), undefined, "C1.1");

    // First connection: replay from cursor, then the transport drops
    // before any terminal event.
    first.push(statusFrame(2));
    first.push(statusFrame(1)); // duplicate of the cursor: must be ignored
    await vi.waitFor(() => expect(seen).toContain("C1.2:status"));
    first.fail();
    await new Promise((r) => setTimeout(r, 0));

    // The second /events call is the reconnect; it carries the last applied
    // cursor rather than the original "after" value.
    await vi.waitFor(() => {
      expect(calls.filter((c) => c.url.includes("/events")).length).toBeGreaterThanOrEqual(2);
    });
    const eventCalls = calls.filter((c) => c.url.includes("/events"));
    const reconnect = eventCalls[eventCalls.length - 1];
    expect(reconnect.method).toBe("GET");
    expect(reconnect.headers["Last-Event-ID"]).toBe("C1.2");

    // Replay a duplicate, then finish on the read route.
    second.push(statusFrame(2));
    second.push(doneFrame(3));
    second.push(doneFrame(4));
    second.close();
    await done;

    expect(seen.filter((s) => s === "C1.3:done")).toHaveLength(1);
    expect(seen).toContain("C1.4:done");
  });
});

describe("submitApproval", () => {
  it("completes when recovery returns the recorded decision in a journal snapshot", async () => {
    const claimId = "CLM-MOB-0007";
    const threadId = "t1";
    const paused = { seq: 173, event: "approval_required", data: { thread_id: threadId } };
    const done = { seq: 359, event: "done", data: { thread_id: threadId, status: "recorded" } };
    const { calls } = mockFetch((_url, init) => new Response(init?.method === "POST"
      ? sseFrame("t1.356", "status", { thread_id: threadId })
      : sseFrame("t1.359", "snapshot", { thread_id: threadId, watermark: 359, events: [paused, done] })));
    const seen: string[] = [];

    await expect(submitApproval(threadId, claimId, "reviewer-1", "k1", {
      choice: "approve", expectedClaimVersion: 1, expectedProposalVersion: 1,
    }, (ev) => seen.push(ev.event), undefined, "t1.173"))
      .resolves.toMatchObject({ cursor: "t1.359", threadId });
    expect(calls.map((call) => call.method)).toEqual(["POST", "GET"]);
    expect(calls[1].headers["Last-Event-ID"]).toBeUndefined();
    expect(seen).toEqual(["snapshot"]);
  });
});
