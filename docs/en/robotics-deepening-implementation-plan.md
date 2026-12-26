# Implementation Plan: Robotics Lesson Deepening (Phases A, B, C and part of E)

> Brief for the implementing AI. Written 2026-12-26 against v3.9.0 (`998e75b`). Planning only; no code has changed.
> Product plan: `docs/en/robotics-interactive-deepening-plan-v2.md` (Chinese original:
> `docs/机器人互动课深化规划_v2.md`). Read both, plus `docs/项目交接总纲.md` and
> `docs/HANDOFF_v3.9.0_机器人互动课.md`, before starting.

## 0. Ground rules

- **Language**: every student- and admin-facing string (lesson content, UI labels, feedback, errors, prompts that
  shape AI output) is **Simplified Chinese**. Code, identifiers and code comments follow existing repo style.
- **Scope**: A (teaching engine), B (AI Course Studio), C (rebuild 2 topics = 6 lessons), and the part of E the
  lessons actually need (see §4). **Not in scope**: D (other 6 topics), human expert review, student trials — list
  those as pending in the handoff.
- **Red lines** (from `docs/数学建模PBL试点规划_v1.md` §十 and the handoff guide): 2 GB single worker, no code
  execution sandbox (student input is parsed, never `eval`/`sympify`d), Credits only via `credit_service`,
  migrations follow the repo rules, positioning banned words (`冲刺` etc.), never edit historical test assertions to
  pass, every round ends with tests → commit → push `origin main` → HANDOFF → doc numbers.
- **Determinism**: every new step kind is judged on the server by deterministic code (no model needed for a pass);
  the browser only previews. Any new computation that exists in both Python and TypeScript gets shared test vectors
  (extend `scripts/gen_sim_vectors.py`).
- **Backward compatibility**: the existing 21 lessons (13 maths + 8 robotics) must keep working unchanged.

## 1. What exists today (do not rebuild)

| Area | Location |
|---|---|
| Step kinds, validation, self-check | `backend/app/services/pbl/schema.py` (`_STEP_PARSERS`, `_step_sim`) |
| Deterministic judging | `backend/app/services/pbl/judge.py` (`check_step`, `check_sim`) |
| Answer-free student view | `backend/app/services/pbl/projection.py` (`step_view`, `sim_face`, `answer_view`) |
| Run state and async judging (text/formula) | `backend/app/services/pbl/sessions.py` (`evaluate_step`, `submit_step`, `_FINISHED`) |
| Simulation models (verdict) | `backend/app/services/pbl/sim/` (8 models, `values_for`, `evaluate`, `catalog`) |
| Simulation models (preview) | `frontend/src/sim/` (TS mirror, `pyRound`, `Lcg`) |
| Experiment bench and 8 scenes | `frontend/src/components/pbl/sim/` (`SimLab.vue`, `*Scene.vue`, `scenes.ts`, `SimChart.vue`) |
| Step rendering | `frontend/src/components/pbl/StepInput.vue`, `frontend/src/views/PblMicroView.vue` |
| Admin editor, preview, drafts | `frontend/src/components/admin/pbl/` (`PblMicroEditor.vue`, `PblSimPreview.vue`, `PblDraftPanel.vue`) |
| Prompts and versioning | `backend/app/services/pbl/prompts.py` (`ENGINEERING_PROMPTS`, `guard_for`) |
| Robotics content | `backend/app/content/pbl/robotics_pack.json` (authored via a generator script; keep using one) |

## 2. Milestones and order

Work in this order; each milestone ends green, committed and pushed.

| # | Milestone | Depends on | Est. |
|---|---|---|---|
| M1 | E-core: safe expression language (Py + TS) and declarative formula models | — | 5 d |
| M2 | A1: storyboard animations + auxiliary layers for all 8 scenes | — | 6 d |
| M3 | A2: `calc_verify`, `diagnose`, `predict`, intent-before-tuning | M2 (predict reveal uses scenes) | 6 d |
| M4 | A3: `formula_sim`, `fit`, within-lesson carry-over | M1 | 6 d |
| M5 | A4: optional challenge steps, animation hints, cross-lesson carry-over | M3, M4 | 3 d |
| M6 | C: rebuild Gimbal PID and Ballistics as 6 lessons + paths | M2–M5 | 5 d |
| M7 | B: AI Course Studio (migration, pipeline, three-column UI) | M3–M5 (studio must know all kinds) | 15 d |
| M8 | Full test run, browser check, docs, handoff | all | 2 d |

M2 and M1 can be built in parallel if two agents are available; M7's backend can start once the content schema of
M3–M4 is frozen.

## 3. Phase A — teaching engine

### A0. Shared rules for new kinds

Each new kind gets, in one change: a parser in `schema.py` (with content self-check where possible), a judge in
`judge.py` (or an async branch in `sessions.evaluate_step` if it uses text judging), an allow-listed view in
`projection.py`, an `answer_view` branch, a TS type in `frontend/src/api/pbl.ts`, a component under
`frontend/src/components/pbl/steps/`, a case in `StepInput.vue`, an `answered` rule in `PblMicroView.vue`, admin
preview support in `PblSimPreview.vue` (rename to a general step preview if needed), coach facts in
`api/v1/pbl.py::_stage_facts`, documentation in `docs/数据接入说明.md`, and tests on both sides.

### A1. `explain` — storyboard animation (M2)

- Content: `frames: [{caption_md, values: {...}, layers: [...], hold_ms?}]` on a registered model (or a formula
  model, §4), plus optional `check: {prompt_md, options[...]}` (a choice question).
- Player: reuses the scene component of the model; steps through frames with 上一步 / 下一步 / 自动播放; animates
  between frames by interpolating `values`; each frame ≤ ~8 s; total ≤ 60 s (validator warns above).
- Pass rule: all frames viewed (client sends `{seen: n}`), and `check` answered correctly if present.
- Validator: frame values inside model bounds, layer ids known for that scene, caption length, frame count 2–12.

### A2. Auxiliary layers for the 8 scenes (M2)

- Add a `layers?: string[]` prop to every scene; register available layer ids per model in a catalogue that exists
  on both sides (`backend/app/services/pbl/sim/layers.py` + `frontend/src/sim/layers.ts`) so content and the studio
  can be validated.
- Layer list (from the product plan §2.4): gimbal `error_arrow`, `pid_terms`, `saturation`; flywheel `energy_loss`,
  `integral_bar`; ballistics `velocity_triangle`, `drag_vector`, `vacuum_path`; ranging `light_path`,
  `similar_triangles`; predict `lead`, `filter_compare`; mecanum `roller_forces`; power `power_area`,
  `buffer_tank`; spin `angle_sum`.
- Some layers need extra trace data (e.g. per-term P/I/D outputs). Add them to the TS trace only — **metrics must not
  change**, so existing vectors stay valid.
- In experiments, the bench shows a 辅助线 toggle per allowed layer (content can whitelist which layers students may
  turn on).

### A3. `calc_verify` — calculate then verify (M3)

- Content: same shape as `sim` (`model`, `fixed`, `params`, `goals`, `reference`) plus `formula_md` (the relation
  students should use).
- UI: number boxes only (units accepted via `parse_number`), **no live preview before submit**; after submit the
  server's result is replayed in the scene with the goals checklist.
- Judge: plug the student's numbers into the model; pass when all goals are met (not exact-match), so any correct
  derivation passes. Feedback reports the resulting metrics.
- Evidence: store attempts; first-attempt pass rate is an acceptance metric (§6 of the product plan).

### A4. `diagnose` — fault diagnosis (M3)

- Content: `model`, `fixed` (the faulty configuration, shown as a read-only replay), `causes[]` and `fixes[]`
  (choice options with feedback; each fix has `apply: {input: value}`), `goals` (what a working fix achieves).
- Judge: correct cause + a fix whose applied configuration meets the goals (computed, not just flagged). Wrong fixes
  return the simulated result of that fix, so students see why it fails.
- Validator: at least one fix meets the goals; the faulty configuration must not.

### A5. `predict` — predict then verify (M3)

- Modes: `choice` (pick the expected behaviour) or `curve` (drag 3–6 handles at fixed x positions on a chart).
- Content: `model`, `fixed`, `change: {input: value}` (what changes), `observe: metric | trace`, `options` or
  `curve_x[]`, and `explain` (keywords + sample, same as `text`).
- Flow: submit prediction → server returns the actual result (scene replay with the prediction overlaid) → student
  writes one explanatory sentence → judged like `text` (keywords offline, model when available).
- Pass rule: explanation not vague. Prediction correctness is recorded as evidence but does not block.

### A6. Intent before tuning (M3)

- Optional `intent` on existing `sim` steps: a choice question (which parameter first, and why). Sliders unlock
  after an answer; wrong intent gets feedback but does not block. Server requires `intent` in the answer when the
  step defines one.

### A7. `formula_sim` — student formula drives the model (M4)

- Content: `model` (must declare a formula hook, see below), `hook` (e.g. `control_law`), `variables` (what the
  student may use, with Chinese labels), `cases[]` (several operating conditions, each with `fixed` and `goals`),
  `reference_expr`.
- Models gain optional hooks: gimbal `control_law(e, ie, w, kp, ki, kd)`, spin `control_law(aim, w_meas, kp, kff)`,
  mecanum `wheel_speeds` (four expressions of `vx, vy, wz, r, L`), predict `aim(x_est, v_est, lead)`. When the hook
  is absent the built-in law is used, so existing content is unchanged.
- Input: plain-math text box with symbol buttons and live KaTeX preview of the parsed expression (from M1).
- Judge: parse with the safe language (M1), run every case, pass when all cases meet their goals. Feedback names the
  failing case and its result; additionally compare with `reference_expr` at sample points to point out "当 e=…
  时你的式子给出 …".
- Validator: `reference_expr` passes all cases; variables are a subset of the hook's inputs.

### A8. `fit` — fit measured data (M4)

- Content: `target` (closed-form expression from M1, e.g. `K*(1-exp(-t/tau))`, or a formula model output), `params`
  to fit (sliders with ranges), `truth` (hidden), `noise` and `seed`, `samples` (x positions), `tolerance`
  (relative error per parameter or an RMSE threshold), optional `save_as` key.
- Data: generated **on the server at validation time** from `truth` + seeded noise, stored in the normalised content
  and sent to the browser as points; `truth` is never projected.
- UI: points + the student's model curve, live RMSE readout.
- Judge: parameters within tolerance of `truth` (or RMSE ≤ threshold, as authored).
- Carry-over: `save_as` stores the fitted value in run state; later steps may reference it in `fixed` as
  `{"from": "<save_as key>"}` (resolved on the server when projecting and judging).

### A9. Optional challenge steps and animation hints (M5)

- `optional: true` on any step: shown with a 挑战 tag and a 跳过挑战 button; skipping records status `skipped`
  (add to the finished set); completing optional steps raises the mastery grade, skipping does not lower it. Check
  `sessions._grade` and delivery readiness.
- `clip` (a short storyboard, same format as `explain.frames`) on any step: after 2 failed attempts the hint panel
  offers the clip in place of the L2 analogy hint.

### A10. Cross-lesson carry-over (M5)

- A lesson may declare `carry_in: {"key": {"from_micro": "<code>", "from_key": "<save_as>", "default": number}}`.
  On start, resolve from the learner's latest completed run of that micro; fall back to `default` with a note
  (「你还没做上一节，先用典型值」). No new table: read existing `pbl_sessions.steps_state`.

## 4. Phase E — the part the lessons need

Decision rule: build exactly what M4 and the C lessons use, plus what lets the studio compose new simple
experiments safely. That means:

1. **Safe expression language** (`backend/app/services/pbl/expr.py`, `frontend/src/sim/expr.ts`):
   numbers, named variables, `+ - * / ^`, unary minus, parentheses, functions `sin cos tan sqrt abs exp log min max
   clamp sign`, constants `pi e`. Hand-written tokenizer + recursive-descent parser → small AST → tree-walking
   evaluator. Limits: ≤ 300 characters, ≤ 200 AST nodes, depth ≤ 30, no assignment, no attribute access, no calls
   outside the whitelist. Division by zero and domain errors return a sentinel that the judge reports as unreadable,
   never an exception. **No `eval`, no `sympify`, no `lambdify`.** Also expose `to_latex(ast)` for previews.
2. **Declarative formula models** (`spec` inline in a step, `model: "formula"`): `states` (≤ 6, with initial
   values), `params` (with bounds), `derivatives` (one expression per state), `outputs` (expressions), `metrics`
   (`final`, `max`, `min`, `time_to(level)`, `rmse_to(data)` over an output), fixed-step integration (`dt`, `duration`
   bounded so steps ≤ 20 000). Executed identically by both sides; covered by shared vectors. A generic
   `FormulaScene.vue` draws chosen outputs as time series.
3. **Where the lessons use it**: Ballistics ③ fits the drag coefficient with a formula model (projectile with
   quadratic drag); Gimbal ③ fits τ with a closed-form expression; Gimbal ② `formula_sim` uses the expression language.
4. **Studio use**: the studio may propose `model: "formula"` experiments; they go through the same validator.
   A generated formula model is flagged 「AI 自建模型，需开发者复核」 in the editor until an admin ticks a
   reviewed box (stored in the content; publish blocker until ticked).
5. **Not in this round**: formula models with custom 2-D scenes, events/collisions, or more than 6 states.

## 5. Phase C — pilot rebuild (6 lessons)

Author with the generator-script approach (keep the script in the repo this time, e.g.
`backend/app/content/pbl/authoring/robotics_v2.py`, so lessons can be regenerated), then load them through the
studio's import to prove it round-trips. Codes and structure:

| Code | Lesson | Required steps (in order) |
|---|---|---|
| `robot-pid-1-see` | 云台为什么会抖 | explain (spring–damper, `pid_terms` layer) → predict (Kp ×2, curve) → sim with `pid_terms` toggle + intent → choice (which term overshoots) |
| `robot-pid-2-calc` | 用算的，不用试的 | explain (ζ and ωn) → numeric (derive ζ) → calc_verify (Kp, Kd for ζ=0.7, ts ≤ 0.3 s) → formula_sim (write u) → optional calc_verify with Ki |
| `robot-pid-3-real` | 真实电机的坑 | fit (τ from noisy step data, `save_as: tau`) → calc_verify using `{"from": "tau"}` → diagnose (saturation + windup) → optional sim (anti-windup clamp) |
| `robot-ball-1-see` | 子弹为什么会下坠 | explain (`velocity_triangle`, `vacuum_path`) → numeric (flight time) → predict (with vs without drag) → sim (hit at 6 m) |
| `robot-ball-2-calc` | 算出抬枪角 | explain (vacuum range formula) → calc_verify (vacuum angle, then compare) → formula_sim or numeric for drag correction → sim (8 m, raised target) |
| `robot-ball-3-real` | 用落点数据校准阻力 | fit (k from impact data, formula model, `save_as: k`) → calc_verify using `{"from": "k"}` → diagnose (bullet-speed fluctuation) → optional sim (hit rate under speed spread) |

- Paths: `path-robot-pid` (3 lessons), `path-robot-ball` (3 lessons); update `path-robot-aim` and
  `path-robot-chassis` to use the new PID/ballistics lessons. Keep the old `robot-gimbal-pid` and `robot-ballistics`
  in the pack but unpublished in paths (do not delete: learners may have runs).
- Every lesson: ≤ 30 minutes, ≥ 1 student output (formula, parameter, or diagnosis), level ① has its first
  interaction within 2 minutes, scenario ≤ 700 characters, 4 hints per step, demo, review Q&A, Chinese only, physics
  values labelled 教学示意值, source `robomaster-univ`.
- Self-check before commit: validator zero errors and warnings; walk every lesson end to end on a migrated DB with
  the authored answers (extend `tests/test_pbl_robotics_v390.py` or add `test_pbl_robotics_v400.py`).
- Pending for humans (record in handoff): competition team member review; small student trial.

## 6. Phase B — AI Course Studio

### B1. Data (one migration, `0057_pbl_authoring`)

- `pbl_authoring_sessions`: id, created_by, title, brief, domain, status (`outline` / `drafting` / `ready` /
  `saved`), outline (jsonb), current_revision, saved_micro_id, created_at, updated_at.
- `pbl_authoring_revisions`: id, session_id, n, pack (jsonb), patch (jsonb), source (`ai` / `operator` /
  `repair` / `import`), note, report (jsonb: errors, warnings, checks), created_at. Unique (session_id, n).
- `pbl_authoring_messages`: id, session_id, role, content, revision_n, tokens, created_at.
- Follow migration red lines (models imported into `app/models/__init__.py`, `__all__`, JSONB variant, revision id
  ≤ 32 chars, explicit downgrade test). New audit verbs need the CHECK constraint migration.

### B2. Pipeline (backend service `services/pbl/studio.py`)

1. `create(brief, domain)` → AI outline (objectives, misconceptions, three-level step plan using allowed kinds).
2. `confirm_outline(edits)` → AI full pack (revision 1).
3. `message(text)` → AI returns **RFC 6902 JSON Patch** against the current pack (fallback: full pack if the patch
   does not apply) → apply → validate.
4. **Auto-repair**: if the validator reports errors, send the errors back to the AI for a patch; at most 2 rounds;
   each round is its own revision with `source=repair`.
5. `simulate_student()` (optional): AI role-plays a beginner over the student projection only (never the answers),
   returns a Chinese report: confusing steps, too easy / too hard, missing hints.
6. `revert(n)`, `branch(n)` (new session from a revision), `save()` → `admin_ops.save_micro(... origin="studio")`,
   lands as `pending` in the existing review gate.
- Prompts (versioned, Engineering group): `pbl_studio_outline`, `pbl_studio_author`, `pbl_studio_repair`,
  `pbl_studio_student`. Each request includes the step-kind contract (generated from the parsers' docstrings or a
  maintained schema summary), the model catalogue, the layer catalogue, the expression-language summary, and one
  example lesson from the v2 pack.
- Execution: model calls are async I/O; run them in a Celery task on a dedicated `pbl_studio` queue (add to the
  worker entrypoint consumer list and `task_routes`), with progress events stored on the session and streamed to the
  browser via SSE (or polled every 2 s). Honour `pbl_ai_channel_id`, `asyncio.wait_for` timeouts, and record usage.
- Endpoints under `/api/v1/admin/pbl/studio/...`: list/create sessions, get session (with revisions summary),
  confirm outline, send message, revert, branch, simulate student, save, delete. All audited. Pass
  `tests/test_router_assembly.py`.

### B3. Interface (new admin tab 「AI 课程工作室」)

- **Left**: conversation (Chinese), quick-action chips (「加一个动画讲解」「把第 N 步改成预测题」「降低难度」
  「加一道故障诊断」), progress while the task runs.
- **Middle**: lesson outline as blocks (情境 / 知识点 / 思路卡 / 每一步 / 动画 / 交付); changed blocks highlighted
  per revision with accept / roll back per block (block-level revert creates a new operator revision); a revision
  timeline with compare (side-by-side text diff of the block JSON) and revert/branch.
- **Right**: student-view preview rendering every step kind with local judging (sim, calc_verify, predict, fit,
  diagnose, formula_sim, explain), plus the validator report and the simulated-student report.
- Saving opens the existing editor for final metadata (source, tags) before it goes to review.

### B4. Tests

- Pipeline with a scripted gateway: outline → pack → patch → validation failure → repair → success; patch fallback;
  timeout; nothing stored as a micro until `save`; audit rows written.
- Frontend: studio component tests (blocks, diff, revert, preview of each kind), API call shapes.

## 7. Testing and acceptance for the whole job

- Backend full suite (pre-import `pymupdf`, see handoff guide §6) and frontend full suite, type check, build — all
  green apart from the 2 known `enable_thinking` failures.
- Shared vectors extended for: every new model hook, the expression evaluator (≥ 200 expressions incl. edge cases),
  formula models.
- Security tests for the expression language: rejects `__import__`, attribute access, very long / deeply nested
  input, unknown functions; never raises.
- Browser check on a scratch migrated DB (learner via dev email code, admin via `scripts/create_admin.py
  --generate`, credentials kept out of chat and deleted afterwards): walk all 6 new lessons end to end; create one
  lesson in the studio with a scripted or real channel through outline → patch → repair → save; check phone width.
- Acceptance (product plan §6) that can be measured now: zero validator errors; every lesson has a student output;
  first interaction of level-① lessons within 2 minutes (by content inspection). The rest needs the student trial.

## 8. Deliverables per milestone

- Code, tests, content generator script, updated `docs/数据接入说明.md` (new kinds, layers, expression language,
  formula models, studio), `docs/HANDOFF_v4.0.0_<主题>.md` per the template (Chinese), version bump to 4.0.0 in
  `frontend/package.json` and `backend/app/core/config.py`, updated numbers in `docs/项目概述.md` and
  `docs/项目交接总纲.md`. Commit and push `origin main` at the end of each milestone, staging files by name (leave
  the user's untracked files `ai_content_export.md`, `promo/`, `上线操作单_v2.3.0.md` alone).

## 9. Open questions to raise, not to decide silently

- Whether old `robot-gimbal-pid` / `robot-ballistics` should be archived once the new lessons are published.
- Default AI channel and budget per studio session.
- Whether AI-built formula models may ever be published without developer review (this plan says no).
