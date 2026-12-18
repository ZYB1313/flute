# Flute — Project Overview (EN)

> Part of the bilingual docs set (`docs/en/`). The Chinese group (`docs/*.md`) is the
> **primary track**; on any conflict, Chinese wins. This set exists so a non-Chinese
> developer or model can take over the project. Companion files:
> `HANDOFF_MASTER.md` (disciplines & environment), `PBL_PILOT_PLAN.md` (PBL roadmap),
> `PROJECT_HANDOFF.md` (how to actually take over).
> Full 13-section detail lives in `docs/项目概述.md` (zh).

## 1. What Flute is

**Flute** (repo name `kb-site`) is a self-hosted learning platform run by a single
operator on one small server. Core loop, and it never changes:

> **A student picks a problem worth learning → the platform matches suitable
> material from its databases → the student learns *with* AI and applies the knowledge.**

Capability stack (all shipped and in production):

- **Obsidian-style knowledge base** — spaces isolate libraries; imports of
  Markdown/PDF/PPT via MinerU parsing; wikilinks, tags, callouts, LaTeX;
  tsvector full-text search; link graph; node versioning.
- **AI study modes** — Q&A chat, quiz generation, Feynman teaching (neon dialog
  tree), big-problem co-writing & error-drill (sympy-whitelist judging).
- **Credits economy** — ledger where balance always equals sum of transactions;
  idempotent spend via `(user_id, ref_key)`; payment via Afdian and an in-site
  QR-code order flow (admin confirms settlement).
- **Self-build library** — users upload their own PDFs and the AI builds a
  queryable knowledge space (own Celery queue).
- **PBL (project-based learning)** — frontend skeleton live since v2.1.2; backend
  Micro-PBL domain is the next build step (schema owned by the dev AI, plan v1.1 §9).
  Product unit = **Micro PBL**: a 20–30 min micro-project from a real contest scenario,
  teaching 1–2 knowledge points, tag-searchable by students.
- **Admin backend, trials, activation codes, invitations, site-config whitelist,
  AI gateway** (two-layer bulkheads + dynamic global valve + circuit breaker).

**Positioning red line:** Flute is **not** a competition-training platform.
Contests (CUMCM / MCM-ICM, later engineering competitions) and big-tech open-source
engineering issues are only **scenario ore** that feeds the PBL model. No copy or
feature may push sprinting, question-prediction, or award-rate narratives.

**Roadmap directions (owner decision, 2026-12-18):** expand subjects from math to
**engineering** (open-source project pain points, engineering-competition banks);
**de-emphasize the China-only framing** — content produced in a **Chinese/English
dual track**; deliver as **multiple documents**, never one mega-file.

## 2. Scale (v2.2.0, measured)

| Area | Value |
|---|---|
| Backend | FastAPI, SQLAlchemy 2 (async), 45 tables, 49 migrations (head `0049_nickname_ai_owner_v220`), 212 endpoints, 75 service modules |
| Backend tests | ~1,940 cases in 151 files (8 known pre-existing failures = baseline) |
| Frontend | Vue 3.5, Vite 7, TS 5.9, Pinia 3, Naive UI; 1,115 cases in 79 specs; 12 stores |
| Infra | PostgreSQL 16, Redis 7, Celery 5.5, nginx; Docker Compose in 3 profiles (core / full / low-memory overlay) |
| Server | 2 GB RAM, 40 GB disk, **uvicorn single worker** — hard constraints, never add heavyweight components |

## 3. Domain invariants (memorize)

1. Credits only through `credit_service`; `(user_id, ref_key)` idempotency; spend records actual deduction.
2. AI prompts are **frozen versioned modules** (`feynman_prompt_v1_0_0 … v1_9`, `quiz_prompt_v1/2/3`); changing behavior = new module + migration, never edit old.
3. All new models must be imported and exported in `models/__init__.py`; enums synchronized in three places + matching audit migration.
4. Routes must be registered in `router.py`; Celery tasks need `imports` + `task_routes`.
5. Revision IDs ≤ 32 chars. Every round ends with the **four-piece ritual**: green tests → commit+push → `docs/HANDOFF_v*.md` → refresh doc numbers.
6. Cross-process state goes through Redis only (single worker).
7. Copyright tiers T1 (cite directly) / T2 (transformative rewrite) / T3 (manual review gate), SPDX license registry, `content_sources` table with human-review gate.
8. Mentor grading is async; no mentor/class features before stage S3.
9. Never commit secrets, `.env`, `backend/backups-local/`, `frontend/.tmp-formula/`.
10. nginx changes must be mirrored into the low-memory compose profile.

## 4. Where to read next

`HANDOFF_MASTER.md` → `PBL_PILOT_PLAN.md` → `PROJECT_HANDOFF.md` → then the zh
master docs (`docs/项目概述.md`, `docs/项目交接总纲.md`) for anything deeper.

---

*EN overview v1 · 2026-12-18 · mirrors v2.2.0 Chinese docs*
