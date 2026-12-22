from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt


OUT = Path(__file__).resolve().parents[1] / "docs" / "presentation"
OUT.mkdir(parents=True, exist_ok=True)
PPTX = OUT / "ClaimSense_Project_Presentation.pptx"

NAVY = RGBColor(10, 31, 68)
BLUE = RGBColor(33, 99, 155)
TEAL = RGBColor(42, 163, 154)
PALE = RGBColor(237, 246, 247)
WHITE = RGBColor(255, 255, 255)
DARK = RGBColor(35, 44, 58)
GRAY = RGBColor(105, 116, 132)
ORANGE = RGBColor(232, 149, 64)
RED = RGBColor(193, 74, 74)


def add_text(slide, text, x, y, w, h, size=20, color=DARK, bold=False,
             align=PP_ALIGN.LEFT):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.clear()
    frame.margin_left = frame.margin_right = Inches(0.05)
    frame.margin_top = frame.margin_bottom = Inches(0.03)
    p = frame.paragraphs[0]
    p.text = text
    p.alignment = align
    r = p.runs[0]
    r.font.name = "Aptos"
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.color.rgb = color
    return box


def add_title(slide, title, kicker=None):
    if kicker:
        add_text(slide, kicker.upper(), 0.65, 0.28, 11.9, 0.3, 10, TEAL, True)
    add_text(slide, title, 0.65, 0.62, 11.9, 0.65, 28, NAVY, True)
    line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.65), Inches(1.34),
                                  Inches(12.0), Inches(0.05))
    line.fill.solid()
    line.fill.fore_color.rgb = TEAL
    line.line.fill.background()


def add_footer(slide, number):
    add_text(slide, "CLAIMSENSE  |  22 DEC 2026", 0.65, 7.12, 5.5, 0.22, 9, GRAY)
    add_text(slide, str(number), 12.1, 7.10, 0.5, 0.22, 9, GRAY, True,
             align=PP_ALIGN.RIGHT)


def add_card(slide, x, y, w, h, title, body, accent=TEAL):
    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                  Inches(x), Inches(y), Inches(w), Inches(h))
    card.fill.solid()
    card.fill.fore_color.rgb = WHITE
    card.line.color.rgb = RGBColor(214, 223, 230)
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                 Inches(x), Inches(y), Inches(0.08), Inches(h))
    bar.fill.solid()
    bar.fill.fore_color.rgb = accent
    bar.line.fill.background()
    add_text(slide, title, x + 0.28, y + 0.18, w - 0.48, 0.42, 16, NAVY, True)
    add_text(slide, body, x + 0.28, y + 0.68, w - 0.48, h - 0.82, 12, DARK)


def add_bullets(slide, items, x, y, w, h, size=16, accent=TEAL):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.clear()
    frame.margin_left = Inches(0.12)
    for i, item in enumerate(items):
        p = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        p.text = item
        p.level = 0
        p.font.name = "Aptos"
        p.font.size = Pt(size)
        p.font.color.rgb = DARK
        p.space_after = Pt(10)
        p.text = "• " + p.text
    return box


prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
blank = prs.slide_layouts[6]

# 1 - title
slide = prs.slides.add_slide(blank)
bg = slide.background.fill
bg.solid()
bg.fore_color.rgb = NAVY
add_text(slide, "CLAIMSENSE", 0.75, 1.25, 11.8, 0.8, 38, WHITE, True)
add_text(slide, "AI-assisted insurance claims triage", 0.75, 2.15, 11.6, 0.65,
         25, TEAL, True)
add_text(slide, "Human approval. Deterministic rules. Recoverable outcomes.",
         0.75, 3.05, 11.6, 0.45, 16, WHITE)
add_text(slide, "Hackathon project  |  22 December 2026", 0.75, 6.55, 8, 0.3,
         11, RGBColor(190, 205, 220))

# 2 - problem
slide = prs.slides.add_slide(blank)
add_title(slide, "The problem: triage is repetitive, consequential, and evidence-heavy",
           "01  PROBLEM")
add_card(slide, 0.65, 1.75, 3.72, 3.8, "Slow manual handling",
         "Handlers read claimant statements, policy terms, documents and claim history for each case.")
add_card(slide, 4.80, 1.75, 3.72, 3.8, "High compliance risk",
         "Fraud, exclusions, missing evidence and payout calculations require consistent precedence.")
add_card(slide, 8.95, 1.75, 3.72, 3.8, "No safe restart",
         "An interrupted workflow must not lose approval state or create a duplicate external action.",
         accent=ORANGE)
add_text(slide, "Success means accurate recommendations without unapproved writes.",
         0.65, 6.05, 12, 0.42, 17, NAVY, True, align=PP_ALIGN.CENTER)
add_footer(slide, 2)

# 3 - product journey
slide = prs.slides.add_slide(blank)
add_title(slide, "One claim, one guarded journey", "02  USER EXPERIENCE")
steps = [
    ("1", "Open queue", "Select a synthetic claim"),
    ("2", "Start triage", "Stream progress and evidence"),
    ("3", "Review", "Decision, clauses, payout and flags"),
    ("4", "Approve", "Approve, edit with note, or reject"),
    ("5", "Record once", "Durable outcome and audit trail"),
]
for i, (n, title, body) in enumerate(steps):
    x = 0.65 + i * 2.47
    circ = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(1.82),
                                  Inches(0.55), Inches(0.55))
    circ.fill.solid()
    circ.fill.fore_color.rgb = TEAL
    circ.line.fill.background()
    add_text(slide, n, x, 1.92, 0.55, 0.25, 13, WHITE, True, align=PP_ALIGN.CENTER)
    add_text(slide, title, x, 2.58, 2.05, 0.38, 15, NAVY, True)
    add_text(slide, body, x, 3.05, 2.05, 1.15, 12, DARK)
add_card(slide, 0.65, 4.85, 12.02, 1.35, "Core behavior",
         "COVERED / NOT_COVERED / NEEDS_INFO / REFER_SIU, with an approval gate before consequential writes.",
         accent=BLUE)
add_footer(slide, 3)

# 4 - architecture
slide = prs.slides.add_slide(blank)
add_title(slide, "Architecture: a narrow agent with strong boundaries", "03  SYSTEM")
layers = [
    ("Browser", "React + Nginx", BLUE),
    ("API", "FastAPI + LangGraph", TEAL),
    ("MCP", "Scoped claims tools", ORANGE),
    ("PostgreSQL", "State + replay + outbox", NAVY),
]
for i, (title, body, color) in enumerate(layers):
    x = 0.75 + i * 3.15
    box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                 Inches(x), Inches(2.05), Inches(2.35), Inches(1.45))
    box.fill.solid()
    box.fill.fore_color.rgb = color
    box.line.fill.background()
    add_text(slide, title, x + 0.15, 2.38, 2.05, 0.32, 16, WHITE, True,
             align=PP_ALIGN.CENTER)
    add_text(slide, body, x + 0.15, 2.86, 2.05, 0.32, 11, WHITE,
             align=PP_ALIGN.CENTER)
    if i < 3:
        add_text(slide, "→", x + 2.38, 2.45, 0.75, 0.35, 20, TEAL, True,
                 align=PP_ALIGN.CENTER)
add_bullets(slide, [
    "PostgreSQL is the system of record and commit boundary",
    "LangGraph owns the workflow; MCP owns the business write",
    "BM25 retrieval is live; pgvector is the target hardening",
], 0.75, 4.15, 7.2, 2.0, 15)
add_card(slide, 8.45, 4.15, 4.15, 2.0, "Design principle",
         "The model proposes. Deterministic code decides factual precedence and settlement. Humans approve consequential actions.",
         accent=TEAL)
add_footer(slide, 4)

# 5 - workflow
slide = prs.slides.add_slide(blank)
add_title(slide, "Decision order is deterministic", "04  WORKFLOW")
sequence = [
    ("Load + screen", "Minimize PII"),
    ("Fraud", "2+ indicators"),
    ("Policy period", "Outside period"),
    ("Exclusion", "Failed cover condition"),
    ("Missing evidence", "NEEDS_INFO"),
    ("Covered", "Calculate payout"),
]
for i, (title, detail) in enumerate(sequence):
    y = 1.78 + i * 0.77
    box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                 Inches(0.75), Inches(y), Inches(5.15), Inches(0.58))
    box.fill.solid()
    box.fill.fore_color.rgb = PALE if i % 2 == 0 else WHITE
    box.line.color.rgb = RGBColor(214, 223, 230)
    add_text(slide, f"{i + 1}. {title}", 0.95, y + 0.13, 2.55, 0.28, 13, NAVY, True)
    add_text(slide, detail, 3.55, y + 0.13, 2.05, 0.28, 11, DARK,
             align=PP_ALIGN.RIGHT)
add_card(slide, 6.45, 1.78, 6.15, 3.35, "Rule precedence",
         "Fraud → policy period → exclusion/failed condition → missing documents → covered.\n\n"
         "The model may judge exclusions and write rationale, but it cannot override facts or arithmetic.",
         accent=ORANGE)
add_card(slide, 6.45, 5.42, 6.15, 1.15, "Settlement",
         "Nearest rupee, never negative. Product caps, deductibles, depreciation and baggage-delay rules are code.",
         accent=BLUE)
add_footer(slide, 5)

# 6 - approval
slide = prs.slides.add_slide(blank)
add_title(slide, "Approval is a security boundary, not a button", "05  HUMAN-IN-THE-LOOP")
add_card(slide, 0.65, 1.75, 3.72, 4.25, "Bind the action",
         "claim_id + claim_version + proposal_version + action_hash + reviewer_id + expiry.",
         accent=BLUE)
add_card(slide, 4.80, 1.75, 3.72, 4.25, "Revalidate at commit",
         "Verified role, organization, claim access and approval limits. Edits create a new proposal and invalidate the old approval.",
         accent=TEAL)
add_card(slide, 8.95, 1.75, 3.72, 4.25, "Fail safe",
         "Reject, stale approval, wrong claim or missing override note: stop with a screened reason and zero writes.",
         accent=RED)
add_footer(slide, 6)

# 7 - safety
slide = prs.slides.add_slide(blank)
add_title(slide, "Safety: data minimization and fail-closed validation", "06  GUARDRAILS")
add_bullets(slide, [
    "Screen PII before graph state, prompts, checkpoints and SSE",
    "Treat claimant text and documents as untrusted instructions",
    "Validate schema, citations, rationale, budget and PII before proposal",
    "Keep raw evidence outside model and trace boundaries",
], 0.75, 1.75, 6.15, 3.8, 17)
add_card(slide, 7.35, 1.75, 5.25, 1.55, "Injection",
         "Canary and refusal fixtures verify that instruction-like text cannot change outcomes.",
         accent=ORANGE)
add_card(slide, 7.35, 3.55, 5.25, 1.55, "Budget failure",
         "Oversize input and exhausted provider budgets route to a terminal state.",
         accent=RED)
add_card(slide, 7.35, 5.35, 5.25, 1.15, "Identity",
         "Prototype uses a simulated, server-validated reviewer; production SSO/OIDC is deferred.",
         accent=BLUE)
add_footer(slide, 7)

# 8 - evaluation
slide = prs.slides.add_slide(blank)
add_title(slide, "Evaluation is tied to metrics and controlled datasets", "07  MEASUREMENT")
metrics = [
    ("≥85%", "Decision accuracy"),
    ("≥85%", "COVERED payout"),
    ("≥90%", "Primary clause"),
    ("100%", "Fraud recall"),
    ("0", "Writes without approval"),
]
for i, (value, label) in enumerate(metrics):
    x = 0.65 + i * 2.47
    add_text(slide, value, x, 1.90, 2.15, 0.65, 26, TEAL, True,
             align=PP_ALIGN.CENTER)
    add_text(slide, label, x, 2.58, 2.15, 0.55, 11, NAVY, True,
             align=PP_ALIGN.CENTER)
add_card(slide, 0.65, 3.55, 5.85, 2.55, "Test protocol",
         "Golden set plus unseen seed; identical policy and claim versions; report exact and ±1 rupee payout; separate primary-clause, citation and missing-document measures.",
         accent=BLUE)
add_card(slide, 6.85, 3.55, 5.75, 2.55, "Evidence to publish",
         "Baseline and candidate reports, failures and retries, p50/p95 latency, provider cost, guardrail canaries and approval-compliance audit.",
         accent=TEAL)
add_footer(slide, 8)

# 9 - delivery
slide = prs.slides.add_slide(blank)
add_title(slide, "Recoverable delivery and observable operations", "08  DELIVERY")
add_bullets(slide, [
    "Transactional outbox: outcome, audit and payout intent commit together",
    "Stable action ID and downstream idempotency key",
    "Delivery states: PENDING, IN_FLIGHT, SUCCEEDED, UNKNOWN, FAILED",
    "Reconciliation and bounded retry prevent duplicate external writes",
], 0.75, 1.75, 6.2, 3.9, 16)
add_card(slide, 7.35, 1.75, 5.25, 1.55, "SSE",
         "Persisted event sequence and replay across restart; expired cursors return an authorized snapshot.",
         accent=BLUE)
add_card(slide, 7.35, 3.55, 5.25, 1.55, "Operations",
         "Clean-clone Compose, migrations, health/readiness, cost, latency and rollout/rollback evidence.",
         accent=TEAL)
add_card(slide, 7.35, 5.35, 5.25, 1.15, "Stretch",
         "Async judge, Langfuse, Redis Streams and multi-replica deployment, gated on measured need.",
         accent=ORANGE)
add_footer(slide, 9)

# 10 - release findings
slide = prs.slides.add_slide(blank)
add_title(slide, "Current checkpoint: strong prototype, hardening remains", "09  RELEASE STATUS")
add_card(slide, 0.65, 1.75, 3.72, 3.7, "Implemented",
         "Full-stack triage UI, FastAPI workflow, MCP tools, deterministic rules, PII guardrails, SSE and side-effect-free evaluation path.",
         accent=TEAL)
add_card(slide, 4.80, 1.75, 3.72, 3.7, "Must harden",
         "Container startup, approval enforcement at the write boundary, terminal guard failures, database-backed atomic outcomes and retry reconciliation.",
         accent=ORANGE)
add_card(slide, 8.95, 1.75, 3.72, 3.7, "Honest limitation",
         "Retrieval remains BM25; pgvector, robust recovery, real authentication and full VM/backup verification are incomplete.",
         accent=RED)
add_text(slide, "Recommendation: release only after P0 build and approval findings are closed.",
         0.65, 6.02, 12, 0.45, 17, NAVY, True, align=PP_ALIGN.CENTER)
add_footer(slide, 10)

# 11 - demo
slide = prs.slides.add_slide(blank)
add_title(slide, "Demo: prove the journey and the boundary", "10  DEMONSTRATION")
add_card(slide, 0.65, 1.75, 3.72, 3.85, "1. Normal journey",
         "Open a claim, start triage, inspect live evidence, review the payout and approve.",
         accent=TEAL)
add_card(slide, 4.80, 1.75, 3.72, 3.85, "2. Approval safety",
         "Reject or edit with note, then show that no consequential write is emitted without a valid bound approval.",
         accent=BLUE)
add_card(slide, 8.95, 1.75, 3.72, 3.85, "3. Controlled failure",
         "Trigger an injection or stale-work canary and show the system stops with no outcome.",
         accent=ORANGE)
add_text(slide, "Close with limits and next evidence to collect.",
         0.65, 6.05, 12, 0.42, 17, NAVY, True, align=PP_ALIGN.CENTER)
add_footer(slide, 11)

prs.save(PPTX)
print(PPTX)
