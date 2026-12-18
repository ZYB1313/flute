# Flute × Math Modeling: Micro PBL Pilot Plan (EN)

> Part of `docs/en/`. Chinese source of truth: `docs/数学建模PBL试点规划_v1.md` (**v1.1,
> rewritten 2026-12-18 per owner directive**). On conflict, Chinese wins.
> v1's "3 large packs + 4-week cohort schedule + S4 long-range commitments" is retired;
> the unit of product is now the **Micro PBL**.

## 0. Positioning (unchanged)

Flute is **not** a competition-prep product. Contest problems are ore for a
**blocker library**: real scenario → extracted sticking point → tagged micro-project.
Success = a student genuinely learns 1–2 knowledge points in one sitting, never contest
results. The main loop must never drift:

> student picks a problem worth learning → database matches material → learn with AI → apply.

## 1. What a Micro PBL is

**A 20–30 minute, self-contained micro-project built from a real competition scenario,
targeting one or two specific knowledge points.** Three acts (short-drama-style
interaction, low text input):

| Act | ~Share | Student does | Artifact |
|---|---|---|---|
| Set-up | 15% | reads rewritten scenario, predicts "I'll get stuck at ___" | prediction line |
| Thread | 40% | **drag/connect shuffled knowledge-block cards into a solution flow** (1–2 decoy blocks included); AI coach watches live, probes, never answers | structured idea-graph JSON |
| Land | 45% | fills each step (sympy/numeric checks + three-tier semantic grading), may ask coach anytime | delivery line "I solved it with ___, because ___" |

Every Micro PBL carries: **attribution** (original problem id + official link, footer),
1–2 **knowledge-point refs** (existing node/wikilink graph), one of 5 **ability
dimensions**, difficulty, `lang` (zh/en/bilingual from day 1).

## 2. Library & discovery (replaces packs & cohorts)

Pipeline: real problem → blocker candidates → transformative rewrite → tag →
**manual review gate** → published row → student searches by tags/knowledge point,
picks freely. First target: **30–50 micros** covering 20–30 high-frequency calculus /
linear-algebra / probability knowledge points. Old Packs A/B/C demoted to optional
"paths" (aggregation views only — micros stay independently completable). No classes,
no fixed schedule; the spaced-review queue is the only platform-initiated touch (≤1
email/week). The W4-showpiece survives as a path-level capstone: map each knowledge
point back to the student's own textbook chapters → personalized review list.

## 3. Sources & copyright (owner directive: attribution-first)

Three layers; only L1 scheduled: **L1 CUMCM / MCM-ICM** (now), L2 big-tech OSS
engineering issues and L3 engineering-competition banks (post-S3, data-triggered, no
dates). Tier rules unchanged (T1 original rewrite / T2 licensed / T3 user-owned).
Copyright posture: **mathematical structure is fact, wording is protected** → always
reskin scenario (people/data/story swapped, structure kept), always cite the original
problem id + official link, never reprint problem text, never ingest winning-paper full
texts (structure-notes only), datasets license-checked (CC0/CC-BY ok, CC-NC labeled,
proprietary = metadata description only), no bundled textbooks (user self-build only,
RAG quotes ≤60 chars). Takedown state machine + `copyright_contact` in site_config.

## 4. AI integration

Three coach personas on the existing gateway & chat SSE lane (free gateway lane for
L0–L3; no code-execution sandbox on 2 GB / single worker; deterministic checks via the
existing sympy whitelist first, LLM only for semantics). Live-coach behaviors per act:
Thread act = topology check + probing questions, never answers; Land act = instant
step verdicts, error-drill queue auto-fed. AI blocker-draft generator for production
(one-shot JSON on a separate small non-stream path; human review before publish).
All prompts versioned/frozen per repo discipline.

## 5. Credits (micro-sized defaults, all tunable via site_config `pbl_credit_prices`)

Invariants unchanged (balance == Σ transactions; `(user_id, ref_key)`;
`pbl:{user}:{micro}:{event}:{seq}`; spend records actual deduction).
Closed-loop moments are **always free** (prediction, idea-graph, delivery line,
L0–L3 coaching, retries — the old 2-credit retry fee is removed: 20-minute units
should invite redo, cap abuse with per-unit counts). Paid points: **L4 similar-problem
demo 3 /micro**, **path capstone review report 12**; production-side draft tool 8/pack.
Trial hook: 2 free L4 per account. Retail: single micro / path / annual pass
(~1.9–2.9 / 9.9 / 199 CNY proposed) — final pricing owned by the dev AI after pilot data.

## 6. Milestones (scheduled only through first pilot)

- **S0** (late Dec 2026–Jan 2027): backend Micro PBL domain (schema shape is the dev
  AI's call, migrations from 0050; tags reuse existing tag system), ProjectView to real API.
- **S1** (Jan–Feb 2027): content_sources registry, blocker-extraction workbench, admin
  "PBL & Sources" group, first 30–50 micros ingested & tagged.
- **S2** (Feb–Mar 2027): three-act UI incl. the idea-graph canvas (brand-new component;
  minimal version = click-order list, drag-connect as enhancement; reuse big-problem
  co-write components for the Land act), live coaching, credits.
- **S3** (Mar–Apr 2027): free pilot with 10–20 students; collect metrics; owner review →
  pricing & scale decisions.
Post-S3 (never pre-scheduled): paid scale pilot, L2/L3 engineering sources, English
track, mentor/class features, institution edition.

## 7. Success metrics (pilot, calibratable defaults)

per-micro completion ≥55%; next-day reopen ≥25%; path penetration ≥20%;
knowledge-point mastery upgrades ≥40%; L4 trigger ≤25% (design metric, not revenue);
30-day retention ≥30%; ≥5 showcase before/after cases. All aggregated from existing
ledgers + new pbl tables — no new instrumentation. Contest participation observed only
as a subsample survey; never a success criterion.

## 8. Freedom clause (co-equal with design rules)

Owner self-declares: "I have never competed; this plan is an early sketch — do not
take it literally." 🔔-marked numbers are defaults, **encouraged to revise**. Open
design areas — no permission needed, just justify in the HANDOFF: blocker-extraction
granularity & knowledge mapping (follow real learner behavior, not expert habits); the
thread-act interaction form; persona count & coaching rhetoric; retrieval/ranking
logic; final pricing. Decision order when unlisted situations arise:
project reality (2 GB, solo ops, existing capability surface) → owner's frame (main
loop, red lines) → real learner behavior → natural laws of learning → platform
feasibility. If all five pass — build boldly; the owner trusts the AI to ship something
that delights.

---

*EN PBL pilot plan v2 (mirrors zh v1.1) · 2026-12-18*
