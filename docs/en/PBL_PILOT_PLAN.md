# Flute — PBL Pilot Plan (EN)

> Chinese source of truth: `docs/数学建模PBL试点规划_v1.md` +
> `docs/项目交接说明_数学建模PBL试点_v1.md`. On conflict, Chinese wins.

## 0. Positioning (read first)

Flute is **not** a competition-preparation product. Math contests (CUMCM, MCM/ICM)
supply **real scenario ore** — authentic problems and the sticking points people hit —
that feeds our PBL education model. Success is measured by *students genuinely learning
and applying knowledge*, never by contest results. Forbidden narratives: sprinting,
question prediction, award rates.

The product shape must never drift from the main loop:

> student picks a problem → database matches suitable material → learn with AI → apply.

## 1. Subject expansion (owner decision, 2026-12-18)

Three material layers; math is only layer 1:

| Layer | Source | License baseline | Access |
|---|---|---|---|
| L1 math modeling | CUMCM / MCM-ICM problems, scenario-rewritten | T2 transformative use | from pilot |
| L2 big-tech open-source pain points | real engineering issues (perf, concurrency, build, observability) from OSS projects; SPDX-registered, upstream license honored | T1 cite + T2 rewrite | from S3 |
| L3 engineering-competition banks | electronic design, mechanical, civil etc.; public statements & judging docs | T2/T3 manual review | after S4 |

Schema hooks: `pbl_projects.kind` reserves `engineering_issue` / `engineering_comp`;
every project pack carries a `lang` field (zh / en / bilingual). **Dual-track content
production**: pilot packs A/B/C are Chinese-first; English track ships alongside from
S3. The zh-track "textbook chapter back-linking" step is replaced in en-track by
OpenStax / MIT OCW style open textbooks.

## 2. Copyright model

- T1: freely citable (licenses allow) — store SPDX id, link, quote limits.
- T2: transformative rewrite into scenario/pack language; no verbatim problem bodies
  from restricted sources.
- T3: needs manual review — blocked behind the `content_sources` registry gate until
  an admin approves.
- All ingested material rows carry source, license, tier, reviewer, timestamp.
  Nothing enters the student-facing database without passing the gate.

## 3. Stages S0–S4

- **S0 — backend domain.** Migrations from 0050: `pbl_projects`, `pbl_blockers`,
  `pbl_progress`, `pbl_blocker_refs`. Models exported in `models/__init__.py`,
  enums in three places, tests + HANDOFF. Frontend skeleton (ProjectView three-pane,
  amber/blue/green blocker states, `stores/project.ts` mock) already online since v2.1.2 —
  replace mocks with API.
- **S1 — material matching.** RAG + tag/link retrieval binds packs to library nodes;
  blocker → resource suggestions.
- **S2 — AI coaching ladder L0–L3** (free GLM-4-Flash chat lane): prompt, decompose,
  learn, solve, verify, express, reflect loop; Feynman and quiz reuse existing engines.
- **S3 — monetization + admin.** L4 demonstration (5 Credits), final review (15),
  async human mentor grading, admin content-source & pack management UI; English track
  begins here.
- **S4 — scale-out.** Engineering sources (L2/L3), bilingual packs, class/cohort
  features only if demand proves real.

## 4. AI deep-integration rules

- Coaching runs through the existing gateway (bulkheads, valve, breaker) — no side doors.
- Prompts are frozen versioned modules; behavior change = new module + migration.
- Long coach transcripts are summarized async (2 GB RAM, single worker — never block
  the request path); grading is async Celery.
- Learning-effect instrumentation: every blocker transition and coach round is an event;
  the value metric is completion & knowledge-application quality, not contest outcomes.

## 5. Open questions awaiting owner

1. External-image display policy (177 CDN links in corpus).
2. Bilingual production flow: zh-first-then-en vs parallel.
3. First concrete L2 engineering-issue source list.

---

*EN PBL pilot plan v1 · 2026-12-18*
