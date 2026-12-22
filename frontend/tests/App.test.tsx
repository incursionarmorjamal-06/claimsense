import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../src/App";
import {
  FakeStream, approvalFrame, claimDetail, claimSummary, decisionFrame,
  doneFrame, jsonResponse, mockFetch, sseFrame, sseResponse, statusFrame,
  triageResultData,
} from "./fakeServer";

const claim2Summary = {
  ...claimSummary, claim_id: "C2", product: "HEALTH",
  claim_type: "medical_expense", status: "awaiting_approval",
};
const claim2Detail = {
  ...claimDetail, claim_id: "C2", product: "HEALTH", claim_type: "medical_expense",
  policy_number: "POL-2", status: "awaiting_approval",
  claimant_statement: "Second claim statement.",
};

function baseRoutes(extra: (url: string, init?: RequestInit) => Response | undefined = () => undefined) {
  return (url: string, init?: RequestInit) => {
    const hit = extra(url, init);
    if (hit) return hit;
    if (url === "/api/claims") return jsonResponse([claimSummary, claim2Summary]);
    if (url === "/api/auto-triage") return jsonResponse({ enabled: false, available: true });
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
    localStorage.setItem("claimsense_role", "reviewer");
  });

  it("enables auto-triage without opening a ticket and replays an existing proposal", async () => {
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/auto-triage" && init?.method === "POST") {
        expect(JSON.parse(String(init.body))).toEqual({ enabled: true });
        return jsonResponse({ enabled: true, available: true });
      }
      if (url === "/api/claims/C1") {
        return jsonResponse({ ...claimDetail, latest_run: { thread_id: "t1", request_key: "auto-t1" } });
      }
      if (url === "/api/claims/C1/events?thread_id=t1") {
        return new Response(sseFrame("t1.2", "snapshot", {
          thread_id: "t1", watermark: 2,
          events: [
            { seq: 1, event: "decision", data: triageResultData({ proposal_version: 3 }) },
            { seq: 2, event: "approval_required", data: {
              thread_id: "t1", run_id: "r1", claim_version: 7, proposal_version: 3,
            } },
          ],
        }));
      }
    }));
    const user = userEvent.setup();
    render(<App />);
    const toggle = await screen.findByRole("checkbox", { name: "Auto-triage" });
    await waitFor(() => expect(toggle).toBeEnabled());
    await user.click(toggle);
    await waitFor(() => expect(toggle).toBeChecked());
    expect(calls.some(({ url }) => url === "/api/claims/C1")).toBe(false);

    await openClaim(user);
    expect(await screen.findByText(/Proposal v3 under review/)).toBeInTheDocument();
    expect(calls.some(({ url }) => url === "/api/claims/C1/triage")).toBe(false);
  });

  it("signs a reviewer in through the JWT API and opens the claims workspace", async () => {
    localStorage.clear();
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/auth/login" && init?.method === "POST") {
        return jsonResponse({
          access_token: "fresh-token",
          reviewer_id: "reviewer-2",
          organization: "Aster",
          role: "reviewer",
        });
      }
      return undefined;
    }));
    const user = userEvent.setup();
    render(<App />);

    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText(/Choose a demo role/i)).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("User ID"), "reviewer-2");
    await user.type(screen.getByLabelText("Password"), "correct-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Claims workspace" })).toBeInTheDocument();
    const loginCall = calls.find((call) => call.url === "/api/auth/login");
    expect(loginCall?.method).toBe("POST");
    expect(JSON.parse(loginCall?.body ?? "{}")).toEqual({
      reviewer_id: "reviewer-2",
      password: "correct-password",
    });
    await waitFor(() => {
      const claimsCall = calls.find((call) => call.url === "/api/claims");
      expect(claimsCall?.headers.Authorization).toBe("Bearer fresh-token");
    });

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(localStorage.getItem("claimsense_access_token")).toBeNull();
  });

  it("shows a sign-in error without opening the workspace", async () => {
    localStorage.clear();
    mockFetch(baseRoutes((url) => url === "/api/auth/login"
      ? jsonResponse({ message: "invalid credentials" }, 401)
      : undefined));
    const user = userEvent.setup();
    render(<App />);

    await user.type(screen.getByLabelText("User ID"), "reviewer-2");
    await user.type(screen.getByLabelText("Password"), "wrong-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("invalid credentials");
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Claims workspace" })).not.toBeInTheDocument();
    expect(localStorage.getItem("claimsense_access_token")).toBeNull();
  });

  it("runs a read MCP tool in the dev workspace and shows its result", async () => {
    localStorage.setItem("claimsense_role", "dev");
    const { calls } = mockFetch(baseRoutes((url) => url === "/api/dev/mcp/tools"
      ? jsonResponse([
        { name: "get_claim", description: "Return screened claim evidence.",
          input_schema: { required: ["claim_id"] }, output_schema: { type: "object" }, runnable: true },
        { name: "record_decision", description: "Commit a reviewed decision.",
          input_schema: { required: ["claim_id", "approval_id"] }, output_schema: null, runnable: false },
      ])
      : url === "/api/dev/mcp/tools/get_claim/run"
        ? jsonResponse({ result: { claim_id: "CLM-1", status: "open" } })
        : undefined));
    const user = userEvent.setup();
    render(<App />);

    expect(await screen.findByRole("heading", { name: "MCP tools (2)" })).toBeInTheDocument();
    const catalog = within(screen.getByRole("region", { name: "MCP tools (2)" }));
    expect(screen.getAllByRole("region")[0]).toHaveAccessibleName("MCP tools (2)");
    expect(screen.getByText("record_decision")).toBeInTheDocument();
    await user.click(screen.getByText("get_claim"));
    expect(screen.getByText("get_claim").closest("details")).toHaveAttribute("open");
    expect(screen.getByRole("heading", { name: "Output schema" })).toBeVisible();
    expect(calls.find((call) => call.url === "/api/dev/mcp/tools")?.headers.Authorization)
      .toBe("Bearer test-token");
    const runner = screen.getByRole("button", { name: "Run tool" });
    expect(runner).toBeDisabled();
    await user.type(catalog.getByLabelText("Claim ID"), "CLM-1");
    await user.click(runner);
    expect(await screen.findByText("Tool result")).toBeVisible();
    expect(screen.getByText(/"status": "open"/)).toBeVisible();
    const runCall = calls.find((call) => call.url === "/api/dev/mcp/tools/get_claim/run");
    expect(runCall?.method).toBe("POST");
    expect(JSON.parse(runCall?.body ?? "{}")).toEqual({ arguments: { claim_id: "CLM-1" } });
    await user.click(screen.getByText("record_decision"));
    expect(screen.getByText("Runs through the approval or delivery workflow.")).toBeVisible();
    expect(screen.getAllByRole("button", { name: "Run tool" })).toHaveLength(1);
  });

  it("lands leaders on the ROI dashboard after sign-in", async () => {
    localStorage.clear();
    mockFetch(baseRoutes((url, init) => {
      if (url === "/api/auth/login" && init?.method === "POST") {
        return jsonResponse({
          access_token: "leader-token",
          reviewer_id: "leader-1",
          organization: "Aster",
          role: "leader",
        });
      }
      if (url === "/api/leader/roi") {
        return jsonResponse({
          generated_at: "2026-12-22T00:00:00Z",
          queue: { total_open: 0, claimed_amount_total: 0, by_status: {}, oldest_open_days: null },
          outcomes: { total: 0, by_decision: {}, payout_amount_total: 0, last_recorded_at: null },
          approvals: {},
          payouts: {},
          cost: {
            assessed_runs: 3, runs_with_cost: 1, total_tokens: 100, total_cost_usd: 0.02,
            avg_cost_usd: 0.02, avg_latency_ms: 100,
          },
        });
      }
      return undefined;
    }));
    const user = userEvent.setup();
    render(<App />);

    await user.type(screen.getByLabelText("User ID"), "leader-1");
    await user.type(screen.getByLabelText("Password"), "leader-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "ROI dashboard" })).toBeInTheDocument();
    expect(screen.getByText("1 of 3 runs accounted for")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /ROI/ })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("heading", { name: "Claims workspace" })).not.toBeInTheDocument();
  });

  it("lands devs on diagnostics and admins on the admin console", async () => {
    localStorage.clear();
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/auth/login" && init?.method === "POST") {
        const body = JSON.parse(init.body as string) as { reviewer_id: string };
        return jsonResponse({
          access_token: `${body.reviewer_id}-token`,
          reviewer_id: body.reviewer_id,
          organization: "Aster",
          role: body.reviewer_id.startsWith("dev") ? "dev" : "admin",
        });
      }
      if (url === "/api/admin/users") return jsonResponse([]);
      return undefined;
    }));
    const user = userEvent.setup();
    const view = render(<App />);

    await user.type(screen.getByLabelText("User ID"), "dev-1");
    await user.type(screen.getByLabelText("Password"), "dev-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Dev diagnostics" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await user.type(screen.getByLabelText("User ID"), "admin-1");
    await user.type(screen.getByLabelText("Password"), "admin-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Admin console" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Create user" })).toBeInTheDocument();
    expect(calls.some((call) => call.url === "/api/admin/users")).toBe(true);

    await user.click(screen.getByRole("button", { name: "Claims" }));
    expect(await screen.findByRole("heading", { name: "Claims workspace" })).toBeInTheDocument();
    view.unmount();
  });

  it("clears an expired JWT session and returns to sign in", async () => {
    mockFetch(baseRoutes((url) => url === "/api/claims"
      ? jsonResponse({ message: "invalid or expired access token" }, 401)
      : undefined));
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Your session expired. Sign in again.");
    expect(localStorage.getItem("claimsense_access_token")).toBeNull();
    expect(localStorage.getItem("claimsense_reviewer_id")).toBeNull();
  });

  it("runs the approval journey and shows the simulated payout receipt", async () => {
    const triage = new FakeStream();
    const approve = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url, init) => {
      if (url === "/api/claims/C1/triage" && init?.method === "POST") return sseResponse(triage);
      if (url === "/api/approvals/t1" && init?.method === "POST") {
        const approvalKey = new Headers(init.headers).get("Idempotency-Key");
        const startKey = calls.find((call) => call.url === "/api/claims/C1/triage")?.headers["Idempotency-Key"];
        return approvalKey && approvalKey === startKey
          ? sseResponse(approve)
          : jsonResponse({ detail: "unknown run" }, 404);
      }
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

    const recommendation = screen.getByRole("button", { name: /Agent recommendation/ });
    const decisionGate = screen.getByRole("button", { name: /Decision gate/ });
    expect(decisionGate).toHaveAttribute("aria-expanded", "true");
    await user.type(screen.getByRole("textbox", { name: /Note/ }), "Reviewed the policy");
    await user.click(recommendation);
    expect(decisionGate).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();

    const citation = screen.getByText(/TRAVEL-2\.2/, { selector: "summary span" });
    await user.click(citation);
    expect(screen.getByText(/Pay INR 5,000/)).toBeVisible();
    await user.click(recommendation);
    expect(recommendation).toHaveAttribute("aria-expanded", "false");
    await user.click(decisionGate);
    expect(screen.getByRole("textbox", { name: /Note/ })).toHaveValue("Reviewed the policy");

    await user.click(screen.getByRole("button", { name: "Approve" }));
    const post = calls.find((c) => c.url === "/api/approvals/t1")!;
    expect(post.method).toBe("POST");
    expect(post.headers["X-Reviewer-ID"]).toBe("reviewer-1");
    const start = calls.find((call) => call.url === "/api/claims/C1/triage")!;
    expect(post.headers["Idempotency-Key"]).toBe(start.headers["Idempotency-Key"]);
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

  it("filters the live queue by claim status and searchable claim fields", async () => {
    mockFetch(baseRoutes());
    const user = userEvent.setup();
    render(<App />);

    expect(await screen.findByRole("button", { name: /C1/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /C2/ })).toBeInTheDocument();

    const statusFilter = screen.getByLabelText("Filter by status");
    await user.selectOptions(statusFilter, "awaiting_approval");
    expect(screen.getByRole("button", { name: /C2/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /C1/ })).not.toBeInTheDocument();

    await user.selectOptions(statusFilter, "all");
    await user.type(screen.getByRole("searchbox", { name: "Search claims" }), "baggage_delay");
    expect(screen.getByRole("button", { name: /C1/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /C2/ })).not.toBeInTheDocument();
  });

  it("updates the queue and claim header to Needs Info after triage", async () => {
    const triage = new FakeStream();
    let status = "open";
    mockFetch(baseRoutes((url) => {
      if (url === "/api/claims") return jsonResponse([{ ...claimSummary, status }, claim2Summary]);
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      return undefined;
    }));
    const user = userEvent.setup();
    render(<App />);

    await openClaim(user);
    expect(screen.getAllByText("Open", { selector: ".status-pill" })).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Start triage" }));
    status = "needs_info";
    triage.push(sseFrame("C1.1", "done", triageResultData({
      decision: "NEEDS_INFO", status: "info_requested", payout_amount: 0,
    })));
    triage.close();

    await waitFor(() => {
      expect(screen.getAllByText("Needs Info", { selector: ".status-pill" })).toHaveLength(2);
    });
    await user.selectOptions(screen.getByLabelText("Filter by status"), "needs_info");
    expect(screen.getByRole("button", { name: /C1/ })).toHaveTextContent("Needs Info");
    expect(screen.queryByRole("button", { name: /C2/ })).not.toBeInTheDocument();
  });

  it("shows a queue load error and retries the request", async () => {
    let attempts = 0;
    const route = baseRoutes();
    const { calls } = mockFetch((url, init) => {
      if (url === "/api/claims") {
        attempts += 1;
        return attempts === 1
          ? jsonResponse({ message: "queue unavailable" }, 503)
          : jsonResponse([claimSummary, claim2Summary]);
      }
      return route(url, init);
    });
    const user = userEvent.setup();
    render(<App />);

    expect(await screen.findByRole("alert")).toHaveTextContent("queue unavailable");
    expect(screen.getByText("Queue unavailable")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry loading claims" }));

    expect(await screen.findByRole("button", { name: /C1/ })).toBeInTheDocument();
    expect(calls.filter((call) => call.url === "/api/claims")).toHaveLength(2);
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

  it("shows the payout limit error below the approval buttons and clears it on retry", async () => {
    const triage = new FakeStream();
    const approve = new FakeStream();
    let submissions = 0;
    mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/approvals/t1") {
        submissions += 1;
        if (submissions === 1) {
          return jsonResponse({ detail: "payout exceeds reviewer limit" }, 422);
        }
        return sseResponse(approve);
      }
      return undefined;
    }));
    render(<App />);
    const user = userEvent.setup();
    await openClaim(user);
    await startTriage(user, triage);

    const approveButton = screen.getByRole("button", { name: "Approve" });
    await user.click(approveButton);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Payout exceeds your approval limit");
    expect(alert).toHaveTextContent("Ask a reviewer with a sufficient payout limit to approve this proposal.");
    expect(approveButton.parentElement?.nextElementSibling).toBe(alert);
    expect(approveButton).toBeEnabled();
    expect(screen.queryByText("Unable to complete this action")).not.toBeInTheDocument();

    await user.click(approveButton);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    approve.push(doneFrame(4));
    approve.close();
    expect(await screen.findByText("Run finished")).toBeInTheDocument();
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
    expect(replay.headers["Idempotency-Key"]).toBe(
      calls.find((call) => call.url === "/api/claims/C1/triage")?.headers["Idempotency-Key"],
    );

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

  it("restores the existing run and draft when returning to a claim", async () => {
    const triage = new FakeStream();
    const approvalData = {
      claim_id: "C1", thread_id: "t1", run_id: "r1", claim_version: 7, proposal_version: 2,
    };
    const events = [
      { seq: 1, event: "status", data: { ...approvalData, node: "assess", message: "assess running" } },
      { seq: 2, event: "decision", data: triageResultData() },
      { seq: 3, event: "approval_required", data: approvalData },
    ];
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") return sseResponse(triage);
      if (url === "/api/claims/C1/events?thread_id=t1") {
        const recorded = calls.some(call => call.url === "/api/approvals/t1");
        const history = recorded
          ? [...events, { seq: 4, event: "done", data: { ...approvalData, status: "recorded" } }]
          : events;
        return new Response(sseFrame(`t1.${history.length}`, "snapshot", {
          thread_id: "t1", watermark: history.length, events: history,
        }));
      }
      if (url === "/api/approvals/t1") return new Response(doneFrame(4, { action_id: null }));
      return undefined;
    }));
    const user = userEvent.setup();
    render(<App />);

    await openClaim(user);
    await startTriage(user, triage);
    await user.type(screen.getByRole("textbox", { name: /Note/ }), "Draft for C1");
    await openClaim(user, "C2");
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();

    await openClaim(user);
    expect(await screen.findByRole("textbox", { name: /Note/ })).toHaveValue("Draft for C1");
    await user.click(screen.getByRole("button", { name: /Agent activity/ }));
    expect(screen.getByText("assess: assess running")).toBeVisible();
    await user.click(screen.getByRole("button", { name: /Agent recommendation/ }));
    expect(screen.getByText(/delay qualifies/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: /Decision gate/ }));
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await screen.findByText(/Decision recorded/);

    await openClaim(user, "C2");
    await openClaim(user);
    expect(await screen.findByText(/Decision recorded/)).toBeVisible();
    const starts = calls.filter(call => call.url === "/api/claims/C1/triage");
    expect(starts).toHaveLength(1);
    for (const call of calls.filter(call => call.url.includes("/events") || call.url.startsWith("/api/approvals"))) {
      expect(call.headers["Idempotency-Key"]).toBe(starts[0].headers["Idempotency-Key"]);
    }
  });

  it("reuses the original start key when switching tickets before the first event", async () => {
    const initial = new FakeStream();
    const resumed = new FakeStream();
    const { calls } = mockFetch(baseRoutes((url) => {
      if (url === "/api/claims/C1/triage") {
        const starts = calls.filter(call => call.url === url);
        if (starts.length === 1) return sseResponse(initial);
        if (starts[0].headers["Idempotency-Key"] === starts.at(-1)?.headers["Idempotency-Key"]) {
          return sseResponse(resumed);
        }
        return jsonResponse({ detail: "started a different run" }, 409);
      }
      return undefined;
    }));
    const user = userEvent.setup();
    render(<App />);

    await openClaim(user);
    await user.click(screen.getByRole("button", { name: "Start triage" }));
    await openClaim(user, "C2");
    initial.close();
    await openClaim(user);
    expect(screen.getByRole("button", { name: "Triage in progress" })).toBeDisabled();
    resumed.push(statusFrame(1));
    expect(await screen.findByText("assess: assess running")).toBeVisible();
    resumed.push(decisionFrame(2));
    resumed.push(approvalFrame(3));
    resumed.close();
    expect(await screen.findByRole("button", { name: "Approve" })).toBeEnabled();
    expect(calls.filter(call => call.url === "/api/claims/C1/triage")).toHaveLength(2);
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
    await act(async () => {
      triage.push(statusFrame(1));
      triage.push(decisionFrame(2));
      triage.push(approvalFrame(3));
      triage.close();
    });
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Approval required"));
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
    await act(async () => { triage.push(statusFrame(1)); }); // carries run_id r1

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
