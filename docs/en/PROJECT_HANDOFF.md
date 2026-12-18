# Flute — How the Takeover Happens (EN)

> The practical procedure for handing the project to a new AI model / developer.
> Chinese source of truth: `docs/项目交接总纲.md` §8.

## 1. Two takeover channels

**Channel A — repository (preferred, complete).**
```
git clone https://github.com/ZYB1313/flute.git
cd flute
```
Then read, in order:
1. `docs/en/PROJECT_OVERVIEW.md` → `docs/en/HANDOFF_MASTER.md` → `docs/en/PBL_PILOT_PLAN.md`
2. `docs/HANDOFF_v2.2.0_文档整理与中英双轨.md` (latest round). Older HANDOFF files have been pruned; use git history if needed.
3. `docs/MASTER_PROMPT.md` — engineering law (calibration note on top distinguishes
   still-valid disciplines from historical status descriptions)
4. `docs/项目概述.md` — full system detail (zh)

Environment setup: Docker Compose profiles (`core` for dev, full + low-memory overlay
for production-like), `backend/.venv` with Python 3.12, frontend `npm ci`.
Secrets (`.env`, AI keys, payment credentials) are **never** in git — the owner
provides them out-of-band at deployment time only.

**Channel B — prompt-fed (no repo access).**
Paste in one session, in this order: `docs/en/PROJECT_OVERVIEW.md` (or the zh feeding
card `docs/PROJECT_OVERVIEW.md`) → `MASTER_PROMPT.md` → the newest HANDOFF → the task.
This gives working context but not full detail; prefer Channel A whenever possible.

## 2. Acceptance test for a successful takeover

A new session "has taken over" when it can, without being told:

1. Run the gates and reproduce the baseline: backend ~1,940 pytest cases
   (8 known failures), frontend 1,115 vitest cases.
2. State the invariants: 45 tables / head 0049 / 212 endpoints; credits
   balance == sum(transactions); frozen prompt modules; single-worker rule.
3. Name the next concrete step: **S0 — backend Micro-PBL domain** (exact schema is the
   dev AI's call per plan v1.1 §9; migrations from 0050; tags reuse the existing tag
   system), wire ProjectView to real APIs, end the round with the four-piece ritual.
4. Recite both red lines: not-a-prep-platform; no secrets in git; and it refuses
   any task that violates them.

If the candidate answers drift from these, send it back to the reading list.

## 3. What the new owner must never do

- Delete or rewrite historical HANDOFF files and §5A/§5B rescue archives.
- "Fix" the 8 baseline test failures by editing assertions.
- Introduce heavyweight components (vector DBs, code-exec sandboxes, multi-worker uvicorn).
- Launch mentor/class features before S3.
- Put Chinese-market exam-sprint framing into any copy.
- Commit keys, `.env`, `backend/backups-local/`, or `frontend/.tmp-formula/`.

## 4. Decision points reserved for the owner

External-image policy; bilingual production flow; first L2 engineering sources;
final sign-off on any new paid Credit price. An AI developer asks, never assumes.

---

*EN takeover procedure v1 · 2026-12-18*
