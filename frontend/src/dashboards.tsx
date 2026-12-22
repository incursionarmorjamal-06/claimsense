import { useCallback, useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type {
  AdminUser,
  AdminUserInput,
  AppRole,
  ClaimDiagnostics,
  McpTool,
  RoiDashboard,
  RunDiagnostics,
  StuckDiagnostics,
  WorkspaceView,
} from "./api";
import {
  createUser,
  getClaimDiagnostics,
  getRoiDashboard,
  getRunDiagnostics,
  getStuckDiagnostics,
  listMcpTools,
  listUsers,
  runMcpTool,
  updateUser,
} from "./api";

const inr = (n: number) => `INR ${n.toLocaleString("en-IN")}`;
const usd = (n: number | null | undefined) =>
  n == null ? "No cost records" : `$${n.toFixed(4)}`;

function formatRole(role: string): string {
  return role.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function formatStatus(value: string): string {
  return value.replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function statusClass(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

interface ShellProps {
  role: AppRole;
  activeView: WorkspaceView;
  reviewerId: string;
  onNavigate: (view: WorkspaceView) => void;
  onSignOut: () => void;
  title: string;
  subtitle: string;
  children: ReactNode;
}

type DashboardProps = Omit<ShellProps, "title" | "subtitle" | "children">;

function WorkspaceShell({
  role, activeView, reviewerId, onNavigate, onSignOut, title, subtitle, children,
}: ShellProps) {
  const items: { view: WorkspaceView; label: string; icon: string; allowed: boolean }[] = [
    { view: "claims", label: "Claims", icon: "▦", allowed: role === "reviewer" || role === "admin" },
    { view: "roi", label: "ROI", icon: "◔", allowed: role === "leader" || role === "admin" },
    { view: "dev", label: "Dev", icon: "⌁", allowed: role === "dev" || role === "admin" },
    { view: "admin", label: "Admin", icon: "⚙", allowed: role === "admin" },
  ];
  const visible = items.filter((item) => item.allowed);
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand-lockup">
          <span className="brand-mark" aria-hidden="true">C</span>
          <div className="brand-copy">
            <strong>ClaimSense</strong>
            <span>{formatRole(role)} workspace</span>
          </div>
        </div>
        <div className="sidebar-section">
          <p className="sidebar-label">Workspace</p>
          <nav aria-label="Workspace navigation">
            {visible.map((item) => (
              <button
                key={item.view}
                type="button"
                className={`nav-item nav-button ${activeView === item.view ? "active" : ""}`}
                aria-current={activeView === item.view ? "page" : undefined}
                onClick={() => onNavigate(item.view)}
              >
                <span className="nav-icon" aria-hidden="true">{item.icon}</span>
                <span>{item.label}</span>
              </button>
            ))}
          </nav>
        </div>
        <div className="sidebar-footer">
          <span className="reviewer-avatar" aria-hidden="true">{reviewerId.slice(0, 1).toUpperCase()}</span>
          <div className="reviewer-details">
            <span>Signed in as</span>
            <strong>{reviewerId}</strong>
          </div>
        </div>
      </aside>

      <div className="app-main">
        <header className="topbar">
          <div className="breadcrumbs">
            <span>Aster General Insurance</span>
            <span aria-hidden="true">/</span>
            <strong>{title}</strong>
          </div>
          <div className="topbar-actions">
            <span className="topbar-context">{formatRole(role)} workspace</span>
            <button type="button" className="signout-button" onClick={onSignOut}>Sign out</button>
          </div>
        </header>
        <main className="page-content">
          <header className="page-heading">
            <div>
              <p className="eyebrow">{formatRole(role)} workspace</p>
              <h1>{title}</h1>
              <p className="page-subtitle">{subtitle}</p>
            </div>
          </header>
          {children}
        </main>
      </div>
    </div>
  );
}

function MetricCard({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return (
    <div className="metric-card">
      <span>{label}</span>
      <strong>{value}</strong>
      {detail && <small>{detail}</small>}
    </div>
  );
}

function ErrorBanner({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error-banner" role="alert">
      <strong>Unable to load dashboard</strong>
      <p>{message}</p>
      {onRetry && <button type="button" className="button button-secondary" onClick={onRetry}>Retry</button>}
    </div>
  );
}

export function LeaderDashboard({
  reviewerId, role, activeView, onNavigate, onSignOut,
}: DashboardProps) {
  const [data, setData] = useState<RoiDashboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    getRoiDashboard(reviewerId)
      .then((result) => { if (active) setData(result); })
      .catch((e) => { if (active) setError(String(e)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [reviewerId, attempt]);

  const payoutStates = data ? Object.entries(data.payouts) : [];
  const payoutSucceeded = data?.payouts.SUCCEEDED?.count ?? 0;
  const payoutTotal = payoutStates.reduce((sum, [, value]) => sum + value.count, 0);
  const deliverySuccess = payoutTotal ? Math.round((payoutSucceeded / payoutTotal) * 100) : null;

  return (
    <WorkspaceShell
      role={role} activeView={activeView} reviewerId={reviewerId}
      onNavigate={onNavigate} onSignOut={onSignOut}
      title="ROI dashboard" subtitle="Operational outcomes, payout delivery and assessment cost."
    >
      {loading && <p className="state-card" role="status">Loading ROI dashboard…</p>}
      {error && <ErrorBanner message={error} onRetry={() => setAttempt((value) => value + 1)} />}
      {data && (
        <div className="dashboard-grid">
          <section className="surface-card metric-grid" aria-label="ROI summary">
            <MetricCard label="Open claimed amount" value={inr(data.queue.claimed_amount_total)} detail={`${data.queue.total_open} open claims`} />
            <MetricCard label="Recorded payout amount" value={inr(data.outcomes.payout_amount_total)} detail={`${data.outcomes.total} outcomes`} />
            <MetricCard label="Decisions recorded" value={String(data.outcomes.total)} detail={Object.entries(data.outcomes.by_decision).map(([k, v]) => `${formatStatus(k)} ${v}`).join(" · ") || "None yet"} />
            <MetricCard label="Payout delivery success" value={deliverySuccess == null ? "No payouts" : `${deliverySuccess}%`} detail={`${payoutSucceeded}/${payoutTotal} succeeded`} />
            <MetricCard label="Accounted assessment cost" value={usd(data.cost.runs_with_cost ? data.cost.total_cost_usd : null)} detail={`${data.cost.runs_with_cost} of ${data.cost.assessed_runs} runs accounted for`} />
            <MetricCard label="Average accounted cost per run" value={usd(data.cost.avg_cost_usd)} detail={data.cost.avg_latency_ms != null ? `avg ${data.cost.avg_latency_ms} ms latency` : "No latency records"} />
            <MetricCard label="Oldest open claim" value={data.queue.oldest_open_days == null ? "—" : `${data.queue.oldest_open_days}d`} detail="Days since incident" />
          </section>

          <div className="dashboard-columns">
            <section className="surface-card" aria-labelledby="queue-breakdown">
              <div className="card-heading"><div><p className="eyebrow">Queue</p><h3 id="queue-breakdown">Open claims by status</h3></div></div>
              <ul className="breakdown-list">
                {Object.entries(data.queue.by_status).sort().map(([status, count]) => (
                  <li key={status}><span>{formatStatus(status)}</span><strong>{count}</strong></li>
                ))}
                {Object.keys(data.queue.by_status).length === 0 && <li><span>No open claims</span><strong>0</strong></li>}
              </ul>
            </section>
            <section className="surface-card" aria-labelledby="payout-breakdown">
              <div className="card-heading"><div><p className="eyebrow">Payouts</p><h3 id="payout-breakdown">Delivery by state</h3></div></div>
              <ul className="breakdown-list">
                {payoutStates.sort().map(([state, value]) => (
                  <li key={state}>
                    <span>{formatStatus(state)}</span>
                    <strong>{value.count} · {inr(value.amount_total)}</strong>
                  </li>
                ))}
                {payoutStates.length === 0 && <li><span>No payouts yet</span><strong>0</strong></li>}
              </ul>
            </section>
            <section className="surface-card" aria-labelledby="approval-breakdown">
              <div className="card-heading"><div><p className="eyebrow">Approvals</p><h3 id="approval-breakdown">Review states</h3></div></div>
              <ul className="breakdown-list">
                {Object.entries(data.approvals).sort().map(([status, count]) => (
                  <li key={status}><span>{formatStatus(status)}</span><strong>{count}</strong></li>
                ))}
                {Object.keys(data.approvals).length === 0 && <li><span>No approvals yet</span><strong>0</strong></li>}
              </ul>
            </section>
          </div>
        </div>
      )}
    </WorkspaceShell>
  );
}

function McpToolRunner({ reviewerId, tool }: { reviewerId: string; tool: McpTool }) {
  const needsClaim = Array.isArray(tool.input_schema.required)
    && tool.input_schema.required.includes("claim_id");
  const [claimId, setClaimId] = useState("");
  const [loading, setLoading] = useState(false);
  const [response, setResponse] = useState<{ result: unknown } | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading || (needsClaim && !claimId.trim())) return;
    setLoading(true);
    setResponse(null);
    setError(null);
    try {
      setResponse(await runMcpTool(reviewerId, tool.name, needsClaim ? { claim_id: claimId.trim() } : {}));
    } catch (failure) {
      setError(String(failure));
    } finally {
      setLoading(false);
    }
  }

  return (
    <form className="mcp-tool-runner" onSubmit={submit}>
      <div className="claim-actions">
        {needsClaim && (
          <label className="field diagnostic-field">
            Claim ID
            <input required value={claimId} disabled={loading} onChange={(event) => setClaimId(event.target.value)} />
          </label>
        )}
        <button type="submit" className="button button-primary" disabled={loading || (needsClaim && !claimId.trim())}>
          {loading ? "Running…" : "Run tool"}
        </button>
      </div>
      {error && <p className="error-banner" role="alert">{error}</p>}
      {response && (
        <>
          <h4 role="status">Tool result</h4>
          <pre className="diagnostic-json">{JSON.stringify(response.result, null, 2)}</pre>
        </>
      )}
    </form>
  );
}

function McpToolCatalog({ reviewerId }: { reviewerId: string }) {
  const [tools, setTools] = useState<McpTool[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [request, setRequest] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    listMcpTools(reviewerId, controller.signal).then(
      (catalog) => {
        if (!controller.signal.aborted) setTools(catalog);
      },
      (failure) => {
        if (!controller.signal.aborted) setError(String(failure));
      },
    );
    return () => controller.abort();
  }, [reviewerId, request]);

  const loading = tools === null && error === null;
  const refresh = () => {
    setTools(null);
    setError(null);
    setRequest((previous) => previous + 1);
  };

  return (
    <section className="surface-card mcp-catalog" aria-labelledby="mcp-tools-title">
      <div className="card-heading">
        <h3 id="mcp-tools-title">MCP tools{tools && ` (${tools.length})`}</h3>
        <button type="button" className="button button-secondary" onClick={refresh} disabled={loading}>
          {error ? "Retry" : "Refresh tools"}
        </button>
      </div>
      {loading && <p role="status">Loading MCP tools…</p>}
      {error && <p className="error-banner" role="alert">{error}</p>}
      {tools?.length === 0 && <p>The MCP server returned no tools.</p>}
      {tools && tools.length > 0 && (
        <ul className="mcp-tools">
          {tools.map((tool) => (
            <li key={tool.name}>
              <details>
                <summary>
                  <code>{tool.name}</code>
                  {tool.description && <span>{tool.description}</span>}
                </summary>
                <h4>Input schema</h4>
                <pre className="diagnostic-json">{JSON.stringify(tool.input_schema, null, 2)}</pre>
                {tool.output_schema && (
                  <>
                    <h4>Output schema</h4>
                    <pre className="diagnostic-json">{JSON.stringify(tool.output_schema, null, 2)}</pre>
                  </>
                )}
                {tool.runnable
                  ? <McpToolRunner reviewerId={reviewerId} tool={tool} />
                  : <p>Runs through the approval or delivery workflow.</p>}
              </details>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function DevConsole({
  reviewerId, role, activeView, onNavigate, onSignOut,
}: DashboardProps) {
  const [claimId, setClaimId] = useState("");
  const [threadId, setThreadId] = useState("");
  const [detail, setDetail] = useState<ClaimDiagnostics | RunDiagnostics | null>(null);
  const [stuck, setStuck] = useState<StuckDiagnostics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const run = useCallback(async (action: () => Promise<void>) => {
    setLoading(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  const checkClaim = () => run(async () => {
    const id = claimId.trim();
    if (!id) { setError("Enter a claim ID."); return; }
    setDetail(await getClaimDiagnostics(reviewerId, id));
    setStuck(null);
  });

  const checkRun = () => run(async () => {
    const id = threadId.trim();
    if (!id) { setError("Enter a run/thread ID."); return; }
    setDetail(await getRunDiagnostics(reviewerId, id));
    setStuck(null);
  });

  const checkStuck = () => run(async () => {
    setStuck(await getStuckDiagnostics(reviewerId));
    setDetail(null);
  });

  return (
    <WorkspaceShell
      role={role} activeView={activeView} reviewerId={reviewerId}
      onNavigate={onNavigate} onSignOut={onSignOut}
      title="Dev diagnostics" subtitle="Inspect MCP tools and check claim and run state."
    >
      <McpToolCatalog key={reviewerId} reviewerId={reviewerId} />

      <section className="surface-card diagnostic-controls" aria-labelledby="diagnostic-controls-title">
        <h3 id="diagnostic-controls-title">Claim and run diagnostics</h3>
        <div className="claim-actions">
          <label className="field diagnostic-field">
            Claim ID
            <input value={claimId} onChange={(e) => setClaimId(e.target.value)} placeholder="CLM-20260001" />
          </label>
          <button type="button" className="button button-primary" onClick={checkClaim} disabled={loading}>Check claim</button>
          <label className="field diagnostic-field">
            Run / thread ID
            <input value={threadId} onChange={(e) => setThreadId(e.target.value)} placeholder="thread id" />
          </label>
          <button type="button" className="button button-secondary" onClick={checkRun} disabled={loading}>Check run</button>
          <button type="button" className="button button-secondary" onClick={checkStuck} disabled={loading}>Check stuck runs</button>
        </div>
        {error && <div className="error-banner" role="alert"><strong>Diagnostics failed</strong><p>{error}</p></div>}
      </section>

      {stuck && (
        <section className="surface-card" aria-labelledby="stuck-title">
          <div className="card-heading"><div><p className="eyebrow">Attention</p><h3 id="stuck-title">Stuck or failed work</h3></div></div>
          <ul className="breakdown-list">
            {stuck.runs.map((run) => (
              <li key={run.thread_id}>
                <span>{run.claim_id} · {run.last_event}</span>
                <strong>{run.reasons.join(", ")}{run.active ? " · active" : ""}</strong>
              </li>
            ))}
            {stuck.payouts.map((payout) => (
              <li key={payout.action_id}>
                <span>{payout.claim_id} · payout {formatStatus(payout.delivery_state)}</span>
                <strong>{payout.attempt_count} attempts</strong>
              </li>
            ))}
            {stuck.runs.length === 0 && stuck.payouts.length === 0 && <li><span>Nothing needs attention</span><strong>0</strong></li>}
          </ul>
          <pre className="diagnostic-json">{JSON.stringify(stuck, null, 2)}</pre>
        </section>
      )}

      {detail && (
        <section className="surface-card" aria-labelledby="detail-title">
          <div className="card-heading"><div><p className="eyebrow">Diagnostics</p><h3 id="detail-title">Run state</h3></div></div>
          <pre className="diagnostic-json">{JSON.stringify(detail, null, 2)}</pre>
        </section>
      )}
    </WorkspaceShell>
  );
}

interface UserFormState {
  reviewer_id: string;
  password: string;
  organization: string;
  role: AppRole;
  enabled: boolean;
  claim_ids: string;
  action_kinds: string[];
  payout_limit: string;
}

const emptyUserForm: UserFormState = {
  reviewer_id: "",
  password: "",
  organization: "Aster",
  role: "reviewer",
  enabled: true,
  claim_ids: "",
  action_kinds: [],
  payout_limit: "0",
};

function parseList(value: string): string[] {
  return value.split(",").map((item) => item.trim()).filter(Boolean);
}

function userToInput(form: UserFormState): AdminUserInput {
  return {
    reviewer_id: form.reviewer_id.trim().toLowerCase(),
    password: form.password,
    organization: form.organization.trim(),
    role: form.role,
    enabled: form.enabled,
    claim_ids: parseList(form.claim_ids),
    action_kinds: form.action_kinds,
    payout_limit: Number(form.payout_limit) || 0,
  };
}

function UserRow({ user, reviewerId, onSaved }: { user: AdminUser; reviewerId: string; onSaved: () => void }) {
  const [role, setRole] = useState<AppRole>(user.role);
  const [enabled, setEnabled] = useState(user.enabled);
  const [claimIds, setClaimIds] = useState(user.claim_ids.join(", "));
  const [actionKinds, setActionKinds] = useState<string[]>(user.action_kinds);
  const [payoutLimit, setPayoutLimit] = useState(String(user.payout_limit));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await updateUser(reviewerId, user.reviewer_id, {
        role,
        enabled,
        claim_ids: parseList(claimIds),
        action_kinds: actionKinds,
        payout_limit: Number(payoutLimit) || 0,
      });
      onSaved();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const toggleAction = (kind: string) => {
    setActionKinds((current) => current.includes(kind)
      ? current.filter((item) => item !== kind)
      : [...current, kind]);
  };

  return (
    <tr>
      <td>
        <strong>{user.reviewer_id}</strong>
        <span className="muted-copy">{user.organization}</span>
      </td>
      <td>
        <select value={role} onChange={(e) => setRole(e.target.value as AppRole)} aria-label={`Role for ${user.reviewer_id}`}>
          <option value="reviewer">Reviewer</option>
          <option value="leader">Leader</option>
          <option value="dev">Dev</option>
          <option value="admin">Admin</option>
        </select>
      </td>
      <td>
        <input value={claimIds} onChange={(e) => setClaimIds(e.target.value)} aria-label={`Claim scope for ${user.reviewer_id}`} placeholder="CLM-1, CLM-2" />
      </td>
      <td>
        <label className="check-line">
          <input type="checkbox" checked={actionKinds.includes("record_decision")} onChange={() => toggleAction("record_decision")} />
          record_decision
        </label>
      </td>
      <td>
        <input className="limit-input" value={payoutLimit} onChange={(e) => setPayoutLimit(e.target.value)} inputMode="numeric" aria-label={`Payout limit for ${user.reviewer_id}`} />
      </td>
      <td>
        <label className="check-line">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Enabled
        </label>
      </td>
      <td>
        <button type="button" className="button button-secondary" onClick={save} disabled={busy}>Save</button>
        {error && <span className="field-error" role="alert">{error}</span>}
      </td>
    </tr>
  );
}

export function AdminConsole({
  reviewerId, role, activeView, onNavigate, onSignOut,
}: DashboardProps) {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [form, setForm] = useState<UserFormState>(emptyUserForm);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const refresh = useCallback(() => setAttempt((value) => value + 1), []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    listUsers(reviewerId)
      .then((result) => { if (active) setUsers(result); })
      .catch((e) => { if (active) setError(String(e)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [reviewerId, attempt]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await createUser(reviewerId, userToInput(form));
      setNotice(`Created ${created.reviewer_id}.`);
      setForm(emptyUserForm);
      refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const toggleAction = (kind: string) => {
    setForm((current) => ({
      ...current,
      action_kinds: current.action_kinds.includes(kind)
        ? current.action_kinds.filter((item) => item !== kind)
        : [...current.action_kinds, kind],
    }));
  };

  return (
    <WorkspaceShell
      role={role} activeView={activeView} reviewerId={reviewerId}
      onNavigate={onNavigate} onSignOut={onSignOut}
      title="Admin console" subtitle="Create users, assign roles, and manage claim scopes."
    >
      <section className="surface-card" aria-labelledby="create-user-title">
        <div className="card-heading"><div><p className="eyebrow">Users</p><h3 id="create-user-title">Create user</h3></div></div>
        <form className="admin-form" onSubmit={submit}>
          <label className="field">User ID<input value={form.reviewer_id} onChange={(e) => setForm({ ...form, reviewer_id: e.target.value })} required minLength={3} pattern="[A-Za-z0-9._-]+" /></label>
          <label className="field">Password<input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} required minLength={8} autoComplete="new-password" /></label>
          <label className="field">Organization<input value={form.organization} onChange={(e) => setForm({ ...form, organization: e.target.value })} required /></label>
          <label className="field">Role
            <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as AppRole })}>
              <option value="reviewer">Reviewer</option>
              <option value="leader">Leader</option>
              <option value="dev">Dev</option>
              <option value="admin">Admin</option>
            </select>
          </label>
          <label className="field">Claim scope<input value={form.claim_ids} onChange={(e) => setForm({ ...form, claim_ids: e.target.value })} placeholder="CLM-1, CLM-2" /></label>
          <label className="field">Payout limit (INR)<input value={form.payout_limit} onChange={(e) => setForm({ ...form, payout_limit: e.target.value })} inputMode="numeric" /></label>
          <div className="field">
            <span className="section-label">Action kinds</span>
            <label className="check-line"><input type="checkbox" checked={form.action_kinds.includes("record_decision")} onChange={() => toggleAction("record_decision")} /> record_decision</label>
          </div>
          <label className="check-line enabled-check"><input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} /> Enabled</label>
          <button type="submit" className="button button-primary" disabled={busy}>{busy ? "Creating…" : "Create user"}</button>
        </form>
        {notice && <p className="signin-notice" role="status">{notice}</p>}
        {error && <div className="error-banner" role="alert"><strong>User update failed</strong><p>{error}</p></div>}
      </section>

      <section className="surface-card" aria-labelledby="users-title">
        <div className="card-heading"><div><p className="eyebrow">Directory</p><h3 id="users-title">Users</h3></div><span className="queue-count">{users.length} users</span></div>
        {loading && <p className="state-card" role="status">Loading users…</p>}
        {!loading && users.length === 0 && <p className="muted-copy">No users found.</p>}
        {users.length > 0 && (
          <div className="table-wrap">
            <table className="admin-table">
              <thead>
                <tr><th>User</th><th>Role</th><th>Claim scope</th><th>Actions</th><th>Payout limit</th><th>Enabled</th><th /></tr>
              </thead>
              <tbody>
                {users.map((user) => (
                  <UserRow key={user.reviewer_id} user={user} reviewerId={reviewerId} onSaved={refresh} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </WorkspaceShell>
  );
}
