import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createClaim, getClaimStatus, login, streamTriage, type ClaimStatus, type IntakePayload, type IntakeResult, type StreamEvent, type TriageResult } from "./api";

type Phase = "form" | "submitting" | "triaging" | "result" | "error";

const PRODUCTS = [
  { value: "MOTOR", label: "Motor", hint: "Accident, flood, theft" },
  { value: "HOME", label: "Home", hint: "Fire, burst pipe, theft" },
  { value: "TRAVEL", label: "Travel", hint: "Cancellation, baggage, medical" },
] as const;

const CLAIM_TYPES: Record<string, string[]> = {
  MOTOR: ["collision", "flood", "theft", "windshield", "own_damage"],
  HOME: ["fire", "burst_pipe", "theft", "storm", "electrical"],
  TRAVEL: ["trip_cancellation", "baggage_delay", "medical_abroad", "trip_interruption"],
};

const NODE_LABELS: Record<string, string> = {
  load_claim: "Loading claim evidence",
  screen_input: "Screening claimant statement",
  fraud_check: "Running fraud checks",
  retrieve_clauses: "Retrieving policy clauses",
  assess: "Assessing coverage",
  settle: "Calculating payout",
  validate_output: "Validating output",
  approval_gate: "Waiting for adjuster approval",
  act: "Recording outcome",
  halt: "Halted",
};

const DOC_SUGGESTIONS = [
  "photos", "repair_estimate", "invoice_or_estimate", "registration_certificate",
  "driving_licence", "hospital_bill", "booking_invoice", "medical_certificate",
  "property_irregularity_report", "fire_brigade_report", "police_fir",
];

interface Scenario {
  product: "MOTOR" | "HOME" | "TRAVEL";
  claimType: string;
  statement: string;
  docs: string[];
  amount: number;
  estimate?: { parts: number; labour: number };
  vehicleAge?: number;
  destination?: string;
  baggageHours?: number;
}

const SCENARIOS: Scenario[] = [
  { product: "MOTOR", claimType: "collision", statement: "A car struck my parked vehicle and damaged its front bumper and headlamp.", docs: ["repair_estimate", "registration_certificate", "driving_licence"], amount: 18000, estimate: { parts: 12000, labour: 6000 }, vehicleAge: 3 },
  { product: "HOME", claimType: "burst_pipe", statement: "A burst pipe damaged furniture in our living room.", docs: ["photos"], amount: 29000 },
  { product: "TRAVEL", claimType: "baggage_delay", statement: "My checked bag arrived 26 hours late.", docs: ["property_irregularity_report"], amount: 5000, destination: "Singapore", baggageHours: 26 },
  { product: "MOTOR", claimType: "flood", statement: "Floodwater reached the doors of our parked car.", docs: ["repair_estimate", "photos"], amount: 34000, estimate: { parts: 24000, labour: 10000 }, vehicleAge: 6 },
  { product: "HOME", claimType: "fire", statement: "An electrical fire damaged a table and cabinets.", docs: ["fire_brigade_report", "repair_estimate"], amount: 45000 },
  { product: "TRAVEL", claimType: "trip_cancellation", statement: "I cancelled my trip after an unexpected hospital admission.", docs: ["medical_certificate"], amount: 22000, destination: "Dubai" },
];

function hashSeed(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function mulberry32(seed: number): () => number {
  let t = seed >>> 0;
  return () => {
    t = (t + 0x6d2b79f5) | 0;
    let r = Math.imul(t ^ (t >>> 15), 1 | t);
    r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

function daysAgoISO(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

function todayISO(offsetDays = 0): string {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  return d.toISOString().slice(0, 10);
}

export default function App() {
  const [signedIn, setSignedIn] = useState(false);
  const [reviewer, setReviewer] = useState("");
  const [password, setPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loggingIn, setLoggingIn] = useState(false);
  const [phase, setPhase] = useState<Phase>("form");
  const [error, setError] = useState<string | null>(null);
  const [intake, setIntake] = useState<IntakeResult | null>(null);
  const [result, setResult] = useState<TriageResult | null>(null);
  const [statuses, setStatuses] = useState<string[]>([]);
  const [seed, setSeed] = useState("");
  const [approval, setApproval] = useState<ClaimStatus | null>(null);
  const [pollExpired, setPollExpired] = useState(false);
  const [bulkRunning, setBulkRunning] = useState(false);
  const [bulkMessage, setBulkMessage] = useState("");

  const [product, setProduct] = useState<(typeof PRODUCTS)[number]["value"]>("MOTOR");
  const [claimType, setClaimType] = useState("collision");
  const [incidentDate, setIncidentDate] = useState(todayISO(-14));
  const [reportedDate, setReportedDate] = useState(todayISO(-2));
  const [amount, setAmount] = useState("25000");
  const [statement, setStatement] = useState("");
  const [docs, setDocs] = useState("photos, repair_estimate");
  const [estimateParts, setEstimateParts] = useState("");
  const [estimateLabour, setEstimateLabour] = useState("");
  const [vehicleAge, setVehicleAge] = useState("");
  const [destination, setDestination] = useState("");
  const [baggageHours, setBaggageHours] = useState("");

  const abortRef = useRef<AbortController | null>(null);

  const reset = () => {
    abortRef.current?.abort();
    setPhase("form");
    setError(null);
    setIntake(null);
    setResult(null);
    setStatuses([]);
    setApproval(null);
    setPollExpired(false);
  };

  const generate = () => {
    const rng = mulberry32(hashSeed(seed.trim() || String(Date.now())));
    const scenario = SCENARIOS[Math.floor(rng() * SCENARIOS.length)];
    const lag = 1 + Math.floor(rng() * 20);
    const incidentDays = 10 + Math.floor(rng() * 20);
    setProduct(scenario.product);
    setClaimType(scenario.claimType);
    setIncidentDate(daysAgoISO(incidentDays));
    setReportedDate(daysAgoISO(Math.max(0, incidentDays - lag)));
    setAmount(String(scenario.amount + Math.floor(rng() * 100) * 150));
    setStatement(`${scenario.statement} I reported it ${lag} days later.`);
    setDocs(scenario.docs.join(", "));
    setEstimateParts(scenario.estimate ? String(scenario.estimate.parts) : "");
    setEstimateLabour(scenario.estimate ? String(scenario.estimate.labour) : "");
    setVehicleAge(scenario.vehicleAge != null ? String(scenario.vehicleAge) : "");
    setDestination(scenario.destination ?? "");
    setBaggageHours(scenario.baggageHours != null ? String(scenario.baggageHours) : "");
  };

  const generateBulk = async () => {
    if (bulkRunning) return;
    setBulkRunning(true);
    const created: string[] = [];
    setBulkMessage("Creating demo claims…");
    try {
      for (let i = 0; i < 10; i++) {
        const scenario = SCENARIOS[i % SCENARIOS.length];
        const claim = await createClaim({
          product: scenario.product,
          claim_type: scenario.claimType,
          incident_date: daysAgoISO(14),
          reported_date: daysAgoISO(2),
          claimed_amount: scenario.amount,
          claimant_statement: scenario.statement,
          documents_received: scenario.docs,
          estimate: scenario.estimate,
          vehicle_age_years: scenario.vehicleAge,
          trip_destination: scenario.destination,
          baggage_delay_hours: scenario.baggageHours,
        });
        created.push(claim.claim_id);
        setBulkMessage(`Created ${created.length} of 10: ${created.join(", ")}`);
      }
    } catch (error) {
      setBulkMessage(`Stopped after ${created.length} of 10 (${created.join(", ") || "none"}). ${String(error)}. Check the main app before trying again.`);
    } finally {
      setBulkRunning(false);
    }
  };

  // Poll the intake status endpoint while a proposal awaits adjuster decision.
  useEffect(() => {
    if (phase !== "result" || !intake || result?.status !== "awaiting_approval" || approval?.outcome) return;
    let ticks = 0;
    const timer = setInterval(async () => {
      ticks += 1;
      if (ticks > 100) {
        setPollExpired(true);
        clearInterval(timer);
        return;
      }
      try {
        const status = await getClaimStatus(intake.claim_id);
        if (status.outcome) setApproval(status);
      } catch { /* transient poll failure; keep trying */ }
    }, 3000);
    return () => clearInterval(timer);
  }, [phase, intake, result, approval]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const payload: IntakePayload = {
      product,
      claim_type: claimType,
      incident_date: incidentDate,
      reported_date: reportedDate,
      claimed_amount: Number(amount) || 0,
      claimant_statement: statement,
      documents_received: docs.split(",").map((d) => d.trim()).filter(Boolean),
    };
    if (estimateParts || estimateLabour) {
      payload.estimate = {
        parts: Number(estimateParts) || 0,
        labour: Number(estimateLabour) || 0,
      };
    }
    if (vehicleAge) payload.vehicle_age_years = Number(vehicleAge);
    if (destination) payload.trip_destination = destination;
    if (baggageHours) payload.baggage_delay_hours = Number(baggageHours);

    setPhase("submitting");
    try {
      const created = await createClaim(payload);
      setIntake(created);
      setPhase("triaging");
      setStatuses([]);
      const seen = new Set<string>();
      const controller = new AbortController();
      abortRef.current = controller;
      await streamTriage(created.claim_id, (ev: StreamEvent) => {
        if (ev.event === "status") {
          const node = String(ev.data.node ?? ev.data.status ?? "");
          const label = NODE_LABELS[node] ?? node;
          if (label && !seen.has(label)) {
            seen.add(label);
            setStatuses((prev) => [...prev, label]);
          }
        } else if (ev.event === "decision" || ev.event === "done") {
          const data = ev.data as unknown as TriageResult;
          if (data && (data.decision || data.status)) setResult(data);
        } else if (ev.event === "error") {
          setError(String(ev.data.message ?? "triage failed"));
        }
      }, controller.signal);
      setPhase("result");
    } catch (err) {
      setError(err instanceof Error ? err.message : "something went wrong");
      setPhase("error");
    }
  };

  const inr = (n?: number) =>
    n == null ? "—" : `₹${n.toLocaleString("en-IN")}`;

  return (
    <div className="stage">
      <div className="phone">
        <header className="phone-header">
          <div className="brand-mark" aria-hidden="true">C</div>
          <div>
            <h1>ClaimSense</h1>
            <p className="subtitle">Mobile claims intake</p>
          </div>
        </header>

        <main className="phone-body">
          {!signedIn && <form className="card" onSubmit={async (event) => {
            event.preventDefault();
            setLoggingIn(true); setLoginError("");
            try { await login(reviewer, password); setPassword(""); setSignedIn(true); }
            catch (error) { setLoginError(String(error)); }
            finally { setLoggingIn(false); }
          }}>
            <h2>Sign in</h2>
            <label>Reviewer ID<input value={reviewer} onChange={(event) => setReviewer(event.target.value)} autoComplete="username" required /></label>
            <label>Password<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /></label>
            {loginError && <p className="notice error" role="alert">{loginError}</p>}
            <button className="primary" disabled={loggingIn}>{loggingIn ? "Signing in…" : "Sign in"}</button>
          </form>}
          {signedIn && (phase === "form" || phase === "error") ? (
            <form className="card" onSubmit={submit}>
              <h2>File a new claim</h2>
              {error && phase === "error" ? <p className="notice error">{error}</p> : null}

              <div className="seed-row">
                <label className="grow">
                  Demo seed
                  <input
                    value={seed}
                    onChange={(e) => setSeed(e.target.value)}
                    placeholder="e.g. demo-7 or leave blank for random"
                  />
                </label>
                <button type="button" className="ghost" onClick={generate}>Generate</button>
              </div>
              <p className="hint">Same seed always produces the same sample claim.</p>
              <button type="button" className="ghost" disabled={bulkRunning} onClick={generateBulk}>
                {bulkRunning ? "Creating demo claims…" : "Create 10 demo claims"}
              </button>
              {bulkMessage && <p className="hint" role="status">{bulkMessage}</p>}

              <label>
                Product
                <select value={product} onChange={(e) => {
                  const next = e.target.value as typeof product;
                  setProduct(next);
                  setClaimType(CLAIM_TYPES[next][0]);
                }}>
                  {PRODUCTS.map((p) => <option key={p.value} value={p.value}>{p.label} — {p.hint}</option>)}
                </select>
              </label>

              <label>
                Claim type
                <input list="claim-types" value={claimType} onChange={(e) => setClaimType(e.target.value)} required />
                <datalist id="claim-types">
                  {CLAIM_TYPES[product].map((t) => <option key={t} value={t} />)}
                </datalist>
              </label>

              <div className="row">
                <label>
                  Incident date
                  <input type="date" value={incidentDate} onChange={(e) => setIncidentDate(e.target.value)} required />
                </label>
                <label>
                  Reported date
                  <input type="date" value={reportedDate} onChange={(e) => setReportedDate(e.target.value)} required />
                </label>
              </div>

              <label>
                Claimed amount (₹)
                <input type="number" min="1" step="1" value={amount} onChange={(e) => setAmount(e.target.value)} required />
              </label>

              <label>
                What happened?
                <textarea
                  rows={4}
                  maxLength={2000}
                  placeholder="Describe the incident in your own words…"
                  value={statement}
                  onChange={(e) => setStatement(e.target.value)}
                  required
                />
              </label>

              <label>
                Documents (comma separated)
                <input
                  list="doc-suggestions"
                  value={docs}
                  onChange={(e) => setDocs(e.target.value)}
                  placeholder="photos, repair_estimate"
                />
                <datalist id="doc-suggestions">
                  {DOC_SUGGESTIONS.map((d) => <option key={d} value={d} />)}
                </datalist>
              </label>

              {product === "MOTOR" && (
                <div className="row">
                  <label>
                    Vehicle age (yrs)
                    <input type="number" min="0" step="0.5" value={vehicleAge} onChange={(e) => setVehicleAge(e.target.value)} />
                  </label>
                  <label>
                    Estimate parts (₹)
                    <input type="number" min="0" value={estimateParts} onChange={(e) => setEstimateParts(e.target.value)} />
                  </label>
                  <label>
                    Estimate labour (₹)
                    <input type="number" min="0" value={estimateLabour} onChange={(e) => setEstimateLabour(e.target.value)} />
                  </label>
                </div>
              )}
              {product === "TRAVEL" && (
                <div className="row">
                  <label>
                    Destination
                    <input value={destination} onChange={(e) => setDestination(e.target.value)} placeholder="Paris" />
                  </label>
                  <label>
                    Baggage delay (hrs)
                    <input type="number" min="0" value={baggageHours} onChange={(e) => setBaggageHours(e.target.value)} />
                  </label>
                </div>
              )}

              <button type="submit" className="primary" disabled={!statement.trim() || bulkRunning}>
                Submit claim
              </button>
              <p className="hint">Claims are triaged automatically by ClaimSense and reviewed by an adjuster before payout.</p>
            </form>
          ) : null}

          {phase === "submitting" && (
            <div className="card center">
              <div className="spinner" aria-hidden="true" />
              <h2>Filing your claim…</h2>
              <p className="hint">Registering with the claims system</p>
            </div>
          )}

          {phase === "triaging" && (
            <div className="card">
              <h2>Triage in progress</h2>
              {intake && <p className="claim-ref">{intake.claim_id} · {intake.policy_number}</p>}
              <ol className="steps">
                {statuses.map((s, i) => <li key={i} className="done">{s}</li>)}
                <li className="active"><span className="spinner small" aria-hidden="true" /> Working…</li>
              </ol>
            </div>
          )}

          {phase === "result" && result && (
            <div className="card">
              <h2>Triage complete</h2>
              {intake && <p className="claim-ref">{intake.claim_id}</p>}
              <div className={`decision decision-${(result.decision ?? "").toLowerCase()}`}>
                {(result.decision ?? "UNKNOWN").replace(/_/g, " ")}
              </div>
              <dl className="facts">
                <div><dt>Payout</dt><dd>{inr(result.payout_amount)}</dd></div>
                <div><dt>Status</dt><dd>{(result.status ?? "").replace(/_/g, " ")}</dd></div>
                <div><dt>Clause</dt><dd>{result.primary_clause || "—"}</dd></div>
                {result.latency_ms != null && <div><dt>Latency</dt><dd>{result.latency_ms} ms</dd></div>}
              </dl>
              {result.missing_documents && result.missing_documents.length > 0 && (
                <p className="notice warn">Missing documents: {result.missing_documents.join(", ")}</p>
              )}
              {result.fraud_indicators && result.fraud_indicators.length > 0 && (
                <p className="notice warn">Fraud indicators flagged: {result.fraud_indicators.join(", ")}</p>
              )}
              {result.rationale && <p className="rationale">{result.rationale}</p>}

              {result.status === "awaiting_approval" && !approval?.outcome && (
                <p className="notice warn">
                  {pollExpired
                    ? "Still awaiting an adjuster decision — approve it from the main app to see the payout here."
                    : "Awaiting adjuster approval — this screen updates automatically once a decision is recorded."}
                </p>
              )}

              {approval?.outcome && (
                <div className="approval">
                  <h3>Adjuster decision</h3>
                  <div className={`decision decision-${(approval.outcome.decision ?? "").toLowerCase()}`}>
                    {(approval.outcome.decision ?? "UNKNOWN").replace(/_/g, " ")}
                  </div>
                  <dl className="facts">
                    <div><dt>Approved payout</dt><dd>{inr(approval.outcome.payout_amount)}</dd></div>
                    {approval.outcome.primary_clause && <div><dt>Clause</dt><dd>{approval.outcome.primary_clause}</dd></div>}
                  </dl>
                  {approval.payouts.map((p) => (
                    <p key={p.action_id} className="notice warn">
                      Payout {inr(p.amount)} — {p.delivery_state.replace(/_/g, " ").toLowerCase()}
                      {p.receipt ? ` · ${p.receipt}` : ""}
                    </p>
                  ))}
                </div>
              )}

              <button type="button" className="primary" onClick={reset}>File another claim</button>
            </div>
          )}

          {phase === "error" && (
            <div className="card center">
              <h2>Something went wrong</h2>
              <p className="notice error">{error}</p>
              <button type="button" className="primary" onClick={reset}>Try again</button>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
