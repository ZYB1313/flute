# Flute — Engineering Handoff Master (EN)

> Disciplines, environment facts, and the standard end-of-round ritual.
> Chinese source of truth: `docs/项目交接总纲.md` (v2.2.0). On conflict, Chinese wins.

## 1. The per-round ritual (four pieces, non-negotiable)

A development round is **not finished** until all four are done:

1. **All tests green** — backend `pytest`, frontend `vitest`, compared against the
   worktree baseline. The repo has **8 known pre-existing backend failures**; they are
   the accepted baseline. Never edit historical assertions just to force green —
   a fix must change behavior or add coverage, verified against a clean worktree.
2. **Commit and push immediately** — `git push origin main`, one round = one push.
   Never batch rounds, never leave work uncommitted.
3. **Write a HANDOFF document** — `docs/HANDOFF_v<version>_<topic>.md` following
   `docs/HANDOFF模板.md`. Keep it under ~3k tokens. If you must cut, cut implementation
   detail — never cut "known deviations" or "next steps".
4. **Refresh the numbers in the docs** — table count, endpoint count, migration head,
   test counts in `docs/项目概述.md` and `docs/项目交接总纲.md` must be reproducible
   with the commands in overview §13.

## 2. Environment facts you cannot lose

- Remote: `https://github.com/ZYB1313/flute.git`, branch `main`. Latest code commit
  before the doc round: `6a1f2ae`.
- Domain `flutekb.cn`; server root `/opt/mywebsite`; 8 production containers:
  `nginx frontend app worker worker-selfbuild beat postgres redis`.
- TLS certs are mounted in **two places** (full and low-memory compose files) — update both.
- Test containers (currently stopped): `kbsite-v17-pg@55432`, `kbsite-v17-rd@56379`;
  `docker start` them after a Docker restart. Set `-e DATABASE_URL=""` when running host-side pytest.
- Database restore needs **two passes** (`pg_restore` misses `node_contents` on the first).
- Windows dev machine quirks: PowerShell 5.1 misreports stderr as errors; MSYS Bash
  converts `/c/...` paths for native binaries — quote or use `cygpath -w`.
- Server backup pruning: `scripts/prune_server_backups.sh`.
- `frontend/package.json` version is stale at `2.1.3` while the product is on `v2.2.0` —
  bump it during the next code round.

## 3. AI gateway invariants

- Two-layer bulkhead + dynamic global valve: valve = sum of enabled channels' slots,
  never a hardcoded constant.
- Free upstream concurrency is counted **per verified account**, not per API key.
- Circuit breaker trips on upstream 429/5xx; SSE passthrough must not buffer.
- Model access is via the platform's AI gateway; the channel roster (names,
  concurrency, keys) lives in the production DB only and is never written into docs.
  Per-feature pricing is in `site_config` whitelist; keys are encrypted at rest,
  never sent to the frontend or committed.

## 4. Credits contract

- Invariant: `balance == sum(transactions)` — enforced and regression-tested.
- Idempotency key `(user_id, ref_key)`; duplicate requests return the original result.
- `spend` records the **actual** deducted amount, not the estimate.
- PBL pricing (plan v1.1): free L0–L3 coaching on the gateway's free chat lane; retries
  free (count-capped); paid points only for L4 demonstration (3 / micro) and path
  capstone review (12).

## 5. Known-issue baseline

- 8 pre-existing backend test failures (documented, do not "fix" by editing assertions).
- 8 pre-existing ruff warnings (baseline).
- Vault corpus has 177 third-party CDN image links; the repo itself contains zero image
  bytes. Owner has not yet decided the external-image display policy.

## 6. Reading order for a new session

1. `docs/en/PROJECT_OVERVIEW.md` (this set)
2. `docs/en/PROJECT_HANDOFF.md` — takeover procedure
3. `docs/en/PBL_PILOT_PLAN.md` — what to build next
4. zh master docs for depth: `docs/项目概述.md`, `docs/项目交接总纲.md`,
   `docs/MASTER_PROMPT.md` (engineering law, still fully in force after the
   2026-12-18 calibration note), latest `docs/HANDOFF_v2.2.0_*.md`

---

*EN handoff master v1 · 2026-12-18*
