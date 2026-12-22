import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../src/App";
import {
  FakeStream, approvalFrame, claimDetail, claimSummary, decisionFrame,
  doneFrame, jsonResponse, mockFetch, sseFrame, sseResponse, statusFrame,
  triageResultData,
} from "./fakeServer";

const claim2Summary = { ...claimSummary, claim_id: "C2" };
const claim2Detail = {
  ...claimDetail, claim_id: "C2", policy_number: "POL-2",
  claimant_statement: "Second claim statement.",
};

function baseRoutes(extra: (url: string, init?: RequestInit) => Response | undefined = () => undefined) {
  return (url: string, init?: RequestInit) => {
    const hit = extra(url, init);
    if (hit) return hit;
    if (url === "/api/claims") return jsonResponse([claimSummary, claim2Summary]);
    if (url === "/api/claims/C1") return jsonResponse(claimDetail);
    if (url === "/api/claims/C2") return jsonResponse(claim2Detail);
    return jsonResponse({ message: `unmocked ${url}` }, 404);
  };
}

async function openClaim(user: ReturnType<typeof userEvent.setup>, id = "C1") {
  await user.click(await screen.findByRole("button", { name: new RegExp(id) }));
  await screen.findByText(/claimant statement/i);
}

async function startTriage(user: ReturnType<typeof userEvent.setup>, stream: FakeStream) {
  await user.click(screen.getByRole("button", { name: "Start triage" }));
  stream.push(statusFrame(1));
  stream.push(decisionFrame(2));
  stream.push(approvalFrame(3));
  stream.close();
  await screen.findByText(/Proposal v2 under review/);
}

describe("App", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    localStorage.setItem("claimsense_access_token", "test-token");
    localStorage.setItem("claimsense_reviewer_id", "reviewer-1");
  });

  it("runs the approval journey and shows the simulated payout receipt", async () => {
    const triage = new FakeStream();
    const approve = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/claims/C1/triage" && init?.method === "POST") return sseResponse(triage);
      if (url === "/api/approvals/t1" && init?.method === "POST") return sseResponse(approve);
      if (url === "/api/claims/C1/payouts/a1") {
        return jsonResponse({ delivery_state: "SUCCEEDED", receipt: "simulated-receipt-1" });
      }
      return undefined;
    }));
    const user = userEvent.setup();
    render(<App />);

    await openClaim(user);
    for (const url of ["/api/claims", "/api/claims/C1"]) {
      expect(calls.find((call) => call.url === url)?.headers["X-Reviewer-ID"]).toBe("reviewer-1");
    }
    await startTriage(user, triage);

    // Cited wording is expandable.
    const summary = document.querySelector(".citation summary");
    expect(summary).not.toBeNull();
    expect(summary).toHaveTextContent("TRAVEL-2.2");
    expect(summary!.closest("details")).toHaveTextContent("Pay INR 5,000");

    await user.click(screen.getByRole("button", { name: "Approve" }));
    const post = calls.find((c) => c.url === "/api/approvals/t1")!;
    expect(post.method).toBe("POST");
    expect(post.headers["X-Reviewer-ID"]).toBe("reviewer-1");
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(JSON.parse(post.body!)).toMatchObject({
      reviewer_id: "reviewer-1", choice: "approve",
      expected_claim_version: 7, expected_proposal_version: 2,
    });

    approve.push(doneFrame(4));
    approve.close();
    expect(await screen.findByText(/Decision recorded · simulated payout succeeded/)).toBeInTheDocument();
    expect(screen.getByText(/Usage: 120 tokens/)).toBeInTheDocument();
    expect(screen.getByText(/receipt simulated-receipt-1/)).toBeInTheDocument();
    expect(screen.queryByText("Approval required")).not.toBeInTheDocument();
  });

  it("sends only one approval request on double-click", async () => {
    const triage = new FakeStream();
    const approve = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/approvals/t1") return sseResponse(approve);
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await startTriage(user, triage);

    const btn = screen.getByRole("button", { name: "Approve" });
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => {
      expect(calls.filter((c) => c.url === "/api/approvals/t1")).toHaveLength(1);
    });
    approve.push(doneFrame(4));
    approve.close();
  });

  it("requires a note and amount for an edit, then shows the new review card", async () => {
    const triage = new FakeStream();
    const approve = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/approvals/t1") return sseResponse(approve);
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await startTriage(user, triage);

    await user.click(screen.getByRole("button", { name: "Approve with edit" }));
    expect(await screen.findByText(/edited payout requires an amount and a note/)).toBeInTheDocument();
    expect(calls.filter((c) => c.url === "/api/approvals/t1")).toHaveLength(0);

    await user.type(screen.getByLabelText(/Note/), "handler verified estimate");
    await user.type(screen.getByLabelText(/Payout override/), "4500");
    await user.click(screen.getByRole("button", { name: "Approve with edit" }));

    await waitFor(() => {
      const post = calls.find((c) => c.url === "/api/approvals/t1");
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toMatchObject({
        choice: "edit", note: "handler verified estimate", payout_override: 4500,
        expected_proposal_version: 2,
      });
    });

    // The edit produces a new proposal version: a fresh review card appears.
    approve.push(approvalFrame(4, 3));
    approve.close();
    expect(await screen.findByText(/Proposal v3 under review/)).toBeInTheDocument();
  });

  it("reloads the authorized snapshot after a stale-review conflict", async () => {
    const triage = new FakeStream();
    const snapshot = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/approvals/t1") {
        return jsonResponse({ code: "stale_proposal", message: "proposal changed" }, 409);
      }
      if (url.startsWith("/api/claims/C1/events")) return sseResponse(snapshot);
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await startTriage(user, triage);

    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => {
      expect(calls.some((c) => c.url.startsWith("/api/claims/C1/events"))).toBe(true);
    });
    const replay = calls.find((c) => c.url.startsWith("/api/claims/C1/events"))!;
    expect(replay.method).toBe("GET");
    expect(replay.headers["Last-Event-ID"]).toBeUndefined();

    snapshot.push(sseFrame("C1.20", "snapshot", {
      claim_id: "C1", thread_id: "t1", run_id: "r1", claim_version: 7,
      proposal_version: 3, phase: "awaiting_approval",
      approval: { thread_id: "t1", run_id: "r1", claim_version: 7, proposal_version: 3 },
      result: triageResultData({ proposal_version: 3, status: "awaiting_approval" }),
    }));
    snapshot.close();
    expect(await screen.findByText(/Proposal v3 under review/)).toBeInTheDocument();
  });

  it("replays journal events from a stale-cursor snapshot", async () => {
    const triage = new FakeStream();
    const snapshot = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/approvals/t1") {
        return jsonResponse({ code: "stale_proposal", message: "proposal changed" }, 409);
      }
      if (url.startsWith("/api/claims/C1/events")) return sseResponse(snapshot);
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await startTriage(user, triage);

    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => {
      expect(calls.some((c) => c.url.startsWith("/api/claims/C1/events"))).toBe(true);
    });
    snapshot.push(sseFrame("t1.20", "snapshot", {
      thread_id: "t1",
      watermark: 20,
      events: [
        { seq: 19, event: "decision", data: triageResultData({ proposal_version: 3 }) },
        { seq: 20, event: "approval_required", data: {
          thread_id: "t1", run_id: "r1", claim_version: 7, proposal_version: 3,
        } },
      ],
    }));
    snapshot.close();
    expect(await screen.findByText(/Proposal v3 under review/)).toBeInTheDocument();
  });

  it("reconnects a dropped run stream through the read route", async () => {
    const triage = new FakeStream();
    const replay = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url.startsWith("/api/claims/C1/events")) return sseResponse(replay);
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);

    await user.click(screen.getByRole("button", { name: "Start triage" }));
    triage.push(statusFrame(1));
    triage.fail(); // transport drops before any terminal event

    await waitFor(() => {
      expect(calls.some((c) => c.url.startsWith("/api/claims/C1/events"))).toBe(true);
    }, { timeout: 3000 });
    const reconnect = calls.find((c) => c.url.startsWith("/api/claims/C1/events"))!;
    expect(reconnect.headers["Last-Event-ID"]).toBe("C1.1");

    replay.push(decisionFrame(2));
    replay.push(approvalFrame(3));
    replay.close();
    expect(await screen.findByText(/Proposal v2 under review/)).toBeInTheDocument();
  });

  it("clears the previous claim while the newly selected claim loads", async () => {
    let finishDetail!: (response: Response) => void;
    const pendingDetail = new Promise<Response>((resolve) => { finishDetail = resolve; });
    const route = baseRoutes();
    const { calls } = mockFetch((url, init) => {
      if (url === "/api/claims/C2") return pendingDetail;
      return route(url, init);
    });
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);

    await user.click(screen.getByRole("button", { name: /C2/ }));
    expect(screen.getByText("Loading claim…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start triage" })).not.toBeInTheDocument();
    expect(calls.some((call) => call.url.endsWith("/triage"))).toBe(false);

    await act(async () => finishDetail(jsonResponse(claim2Detail)));
    expect(await screen.findByText("Second claim statement.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start triage" })).toBeEnabled();
  });

  it("discards delayed frames from a previously selected claim", async () => {
    const streamA = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(streamA);
      if (url === "/api/claims/C2/triage") return sseResponse(new FakeStream());
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user, "C1");
    await user.click(screen.getByRole("button", { name: "Start triage" }));
    streamA.push(statusFrame(1)); // binds run t1/r1 to C1

    // Switch claims before C1's delayed frames arrive.
    await user.click(screen.getByRole("button", { name: /C2/ }));
    await screen.findByText("Second claim statement.");

    streamA.push(decisionFrame(2));
    streamA.push(approvalFrame(3));
    streamA.close();
    await new Promise((r) => setTimeout(r, 50));

    expect(screen.queryByText(/Recommendation:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Proposal v2 under review/)).not.toBeInTheDocument();
    expect(calls.filter((c) => c.url === "/api/claims/C2/triage")).toHaveLength(0);
  });

  it("supports keyboard activation and announces status via aria-live", async () => {
    const triage = new FakeStream();
    mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();

    const row = await screen.findByRole("button", { name: /C1/ });
    expect(row.tagName).toBe("BUTTON");
    row.focus();
    await user.keyboard("{Enter}");
    await screen.findByText(/My checked bag arrived twelve hours late/);

    const live = screen.getByRole("status");
    expect(live).toHaveAttribute("aria-live", "polite");

    await user.click(screen.getByRole("button", { name: "Start triage" }));
    expect(live.textContent).toContain("Triage started");
    triage.push(statusFrame(1));
    triage.push(decisionFrame(2));
    triage.push(approvalFrame(3));
    triage.close();
    await waitFor(() => expect(live.textContent).toContain("Approval required"));
  });

  it("sends an explicit cancel and waits for the server's terminal state", async () => {
    const triage = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/runs/r1/cancel" && init?.method === "POST") return jsonResponse({ status: "cancelling" });
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await user.click(screen.getByRole("button", { name: "Start triage" }));
    triage.push(statusFrame(1)); // carries run_id r1

    await user.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => {
      const cancel = calls.find((c) => c.url === "/api/runs/r1/cancel");
      expect(cancel).toBeTruthy();
      expect(cancel!.method).toBe("POST");
      expect(cancel!.headers["X-Reviewer-ID"]).toBe("reviewer-1");
    });

    // The subscription stays open until the server reports the outcome.
    triage.push(doneFrame(2, { status: "cancelled", delivery_state: null }));
    triage.close();
    expect(await screen.findByText(/status cancelled/)).toBeInTheDocument();
  });

  it("queues Stop until the first status provides the run ID", async () => {
    const triage = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/runs/r1/cancel") return jsonResponse({ status: "cancelling" });
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await user.click(screen.getByRole("button", { name: "Start triage" }));
    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(screen.getByRole("button", { name: "Stopping…" })).toBeDisabled();
    expect(calls.some((call) => call.url.endsWith("/cancel"))).toBe(false);

    triage.push(statusFrame(1));
    await waitFor(() => {
      const cancel = calls.find((call) => call.url === "/api/runs/r1/cancel");
      expect(cancel?.method).toBe("POST");
      expect(cancel?.headers["Idempotency-Key"]).toBeTruthy();
    });
    triage.push(doneFrame(2, { status: "cancelled", delivery_state: null }));
    triage.close();
    expect(await screen.findByText(/status cancelled/)).toBeInTheDocument();
  });

  it("shows an error on failure and retries the run", async () => {
    const triage = new FakeStream();
    let attempts = 0;
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") {
        attempts += 1;
        return attempts === 1
          ? jsonResponse({ message: "upstream exploded" }, 500)
          : sseResponse(triage);
      }
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);

    await user.click(screen.getByRole("button", { name: "Start triage" }));
    expect(await screen.findByText(/upstream exploded/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    triage.push(statusFrame(1));
    triage.push(decisionFrame(2));
    triage.push(approvalFrame(3));
    triage.close();
    expect(await screen.findByText(/Proposal v2 under review/)).toBeInTheDocument();
    expect(calls.filter((c) => c.url === "/api/claims/C1/triage")).toHaveLength(2);
  });
});
