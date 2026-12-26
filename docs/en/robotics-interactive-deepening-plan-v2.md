# Flute Robotics Interactive Lessons: Deepening Plan v2

> Status: plan, not yet implemented. Written 2026-12-26, baseline v3.9.0 (commit `998e75b`).
> Trigger: customer feedback that the existing 8 robotics lessons are "too thin, just pressing a few buttons, like an
> interactive shell". Customer requirements: deeper content that is still easy to get started with, with animated
> explanations where needed; lessons can be generated and iterated repeatedly in the admin console together with a
> course-authoring AI. This round only adjusts lesson quality; no new subjects.

---

## 1. Why the current lessons are shallow (diagnosis)

| Symptom | Root cause | Evidence |
|---|---|---|
| Students only drag sliders | Both experiments in every lesson are "drag until it turns green"; blind trial and error passes without understanding the principle | All 16 experiments across the 8 lessons are the same kind of tuning task; `min_trials` limits attempts, not thinking |
| Nothing is "taught" | Lessons contain no explanation: each knowledge point has only a one-sentence `brief`, no animation showing "why" | Scenario → cards → 4–5 answer steps → delivery, with no explanation stage |
| Students produce nothing | Students write no formulas, calculate no parameters, make no judgements; parameters come from guessing | Calculation steps and experiments are independent; computed numbers are never verified in the simulation |
| Does not feel like real engineering | No measured data, no fault finding, no trade-offs | Real teams spend their days identifying motor parameters, reading curves, finding causes; none of that is in the lessons |
| Lessons are islands | Each lesson stands alone; nothing from the previous lesson is needed in the next | Paths only order lessons; they do not carry results forward |

Conclusion: the problem is not the visuals but **the design of the learning tasks**. "Tune until green" must be
replaced with "think first, then calculate, then verify, then explain", and when students get stuck, animation must
make the principle clear.

---

## 2. What the deepened lessons look like

### 2.1 Each topic split into three "chapter" levels, each lesson still ≤30 minutes

Keep the 30-minute cognitive-load hard cap; each topic grows from 1 lesson to 2–3 lessons strung together by a path,
and results from one lesson carry into the next:

| Level | What students do | Difficulty |
|---|---|---|
| ① Understand | Animated explanation → predict then verify → take apart the effect of each term | Introductory, anyone can start |
| ② Calculate it | Derive parameters or write a control law from formulas, **plug them into the simulation to verify**, no more blind tuning | Standard |
| ③ Real-robot pitfalls | Identify parameters from "measured data", find faults, make trade-offs under constraints | Challenge, optional |

### 2.2 Example: "Gimbal PID" goes from 1 lesson to 3

**① Why does the gimbal shake (understand)**
1. **Animated explanation**: error acts like a spring (P), rotational speed like a damper (D), accumulated error like
   gradually adding weight (I); played step by step, one sentence per step.
2. **Predict first**: what will the curve do if Kp doubles? Students first draw their guess on the chart, then run;
   the two curves are overlaid for comparison.
3. **Take it apart**: turn on "per-term display" — the outputs of P, I and D are drawn as three curves — and find
   which term makes the gimbal overshoot.
4. **Stabilise it**: keep the original tuning experiment, but students must first answer "which term do you plan to
   change, and why" before they can start tuning.

**② Calculate, don't guess (calculate it)**
1. **Derive**: given the gimbal's second-order model, compute the damping ratio ζ = (1+Kd) / (2√(τ·Kp)).
2. **Calculate the parameters**: with ζ = 0.7 and settling time ≤ 0.3 s required, **first calculate Kp and Kd**, then
   plug them into the simulation in one click; calculated correctly, it passes first time.
3. **Write the control law**: students write u = Kp·e + Ki·∫e − Kd·ω themselves, and **the simulation runs on the
   formula the student wrote**; if it is wrong, the gimbal really spins out of control.

**③ Real motor pitfalls (challenge)**
1. **System identification**: given a noisy "measured step curve", drag the model curve to fit it and identify the
   motor time constant τ.
2. **Redesign with your own τ**: recompute the parameters with the τ identified in the previous step and verify.
3. **Fault diagnosis**: given an abnormal curve with "output saturation + integral windup", identify the cause,
   choose a fix, and verify in the simulation whether the fix works.
4. **Delivery**: write a tuning note for teammates; the AI only asks follow-up questions and never writes it for them.

The other 7 topics follow the same three-level design; Section 3 lists the deepening points for each topic.

### 2.3 Six new kinds of "interaction that requires thinking" (all judged deterministically on the server)

| Step kind | What students do | Problem it solves |
|---|---|---|
| `explain` animated explanation | Watch an explanation animation step by step, can pause and rewind; a small question in the middle confirms understanding | Adds the "teaching" part |
| `predict` predict then verify | First draw a predicted curve or choose a predicted result, then run the simulation to compare, and finally explain the difference in one sentence | Think before acting |
| `calc_verify` calculate then verify | Calculate parameters from formulas; the system automatically plugs them into the simulation; passes only if the simulation meets the goals | Connects calculation and experiment |
| `formula_sim` formula-driven | The formula the student writes becomes part of the simulation and is tested under several operating conditions | Students genuinely produce a model |
| `fit` data fitting | Drag a model curve to fit noisy measured data; the identified parameter can be carried into later steps | Real engineering system identification |
| `diagnose` fault diagnosis | Look at the symptom → choose the cause → choose the fix → verify the fix in the simulation | Troubleshoot like a team |

The original tuning experiments are kept, but changed to "state your intention first, then act", and may require a
sentence explaining why.

### 2.4 How the animated explanations are made

- **Use "storyboard scripts" to drive the existing simulation scenes**, not video: each frame is one line of narration
  + a set of parameters + some auxiliary layers.
  The benefit is that they can change along with the content, can be generated by AI, and are fully consistent with
  the experiment scenes students operate.
- **Add "auxiliary layers" to the 8 scenes**, available in both explanations and experiments:

| Scene | Auxiliary layers |
|---|---|
| Gimbal | Error arrow, P/I/D per-term output curves, saturation region marker |
| Flywheel | Per-shot energy-loss diagram, integral accumulation bar |
| Ballistics | Velocity decomposition triangle, drag vector, vacuum trajectory comparison |
| Ranging | Pinhole imaging light path, similar-triangle annotation |
| Predictive shooting | Lead diagram, before/after filtering comparison |
| Mecanum | Roller force vectors on each wheel and their resultant |
| Power | Area diagram of power = force × speed, buffer energy "reservoir" |
| Spinning top | Overlay diagram of chassis angle and gimbal counter-rotation angle |

- **Animation appears automatically when stuck**: after two failed attempts at the same step, the "analogy" level of
  the hint ladder is replaced by the corresponding animation clip.

### 2.5 How to stay "easy to get started"

- **The first thing in every lesson is understanding**: watch a 1-minute animation first; the first interaction is a
  prediction with no pressure of right or wrong.
- **Each step has only one clear goal**, and the starting scene already shows "what is wrong".
- **Challenge steps are optional**: the lesson can be completed without them; doing them earns a higher mastery level.
- **Adaptive**: when stuck repeatedly, give animation and finer hints; when passing smoothly, recommend challenge steps.
- **Results carry between lessons**: parameters identified and formulas written in one lesson are reused directly in
  the next, so students feel "I am building a robot".

---

## 3. Deepening points for the 8 topics

| Topic | ① Understand | ② Calculate it | ③ Real-robot pitfalls |
|---|---|---|---|
| Gimbal PID | Spring–damper analogy animation; P/I/D per term | Compute Kp/Kd from ζ, ωn; write the control law that drives the gimbal | Identify motor τ; diagnose saturation and integral windup |
| Flywheel bullet speed | "Each shot takes energy away" animation | Compute the required gain from disturbance size and recovery time | Trade-off between setpoint margin and over-speed penalty; diagnose voltage drop |
| Ballistic compensation | Velocity decomposition and gravity drop animation | Derive the vacuum elevation-angle formula, then compare with the simulation with drag | Fit drag coefficient k from impact-point data; hit rate under bullet-speed fluctuation |
| Armor-plate ranging | Pinhole imaging light-path animation | Derive error propagation: pixel error → distance error | Lens choice trade-off (field of view vs precision); error with a tilted armor plate |
| Predictive shooting | Lead animation; effect of noise on speed estimation | Write the α-β filter update equations and drive the simulation | Tune filter parameters from log data; failure analysis when the target reverses |
| Mecanum chassis | Roller force composition animation | Write the four inverse-kinematics equations, checked against several target points together | Diagnose trajectory deviation when wheels slip |
| Power limit | P = F·v and buffer "reservoir" animation | Compute the optimal acceleration and top speed from the power limit | Design a strategy that limits speed dynamically by remaining buffer energy |
| Spinning top | Chassis and gimbal angle superposition animation | Derive the feed-forward ratio; write the feed-forward + feedback control law | Effect of gyroscope delay on error; delay compensation |

Total: 8 topics × 2–3 lessons ≈ **20 lessons**, plus 8 topic paths and 2 overall paths (accurate shooting, fast and
stable chassis).

---

## 4. Admin "AI Course Studio"

Goal: operators **iterate on a lesson repeatedly through conversation** with the course-authoring AI in the admin
console, preview what students will see at any time, and only when satisfied send it into the existing review and
publishing workflow.

### 4.1 Interface (three columns)

| Left: chat with the AI | Middle: lesson outline and changes | Right: student-view preview |
|---|---|---|
| Make requests in natural language, e.g. "change step 3 to a prediction question", "make the animation slower", "add a fault-diagnosis step" | The lesson is shown in blocks: "scenario / thinking cards / steps / animations"; each AI change is marked, and can be accepted or rolled back block by block | Experiment benches and animations render live and can be played directly; the validation report sits alongside |

### 4.2 Generation workflow

1. **Write a brief**: facts of the real problem, target students, knowledge points to learn (facts only; do not paste
   original rule text).
2. **AI proposes an outline**: learning objectives, common student misconceptions, three-level step plan; the
   operator confirms or edits the outline.
3. **AI fills in the content**: scenario, thinking cards, each step, animation storyboards, hint ladder, review Q&A.
4. **Automatic self-check** (no human needed):
   - each experiment's reference answer is recomputed with the server model, and the starting parameters must not
     already pass;
   - calculation answers are checked with symbolic computation or the simulation;
   - hints must not leak answers; banned words, scenario length and duration cap are checked;
   - problems that fail are **automatically handed back to the AI to fix**, for up to a few rounds; only those it
     cannot fix are flagged in red for the operator.
5. **Simulated student trial** (optional): have the AI role-play a beginner and walk through the lesson, reporting
   what is confusing and which steps are too hard or too easy.
6. **Iterate repeatedly**: the operator keeps refining through conversation; every change is a new version that can
   be compared, rolled back or branched.
7. **Save as a micro project awaiting review**, going through the existing review, attribution and publishing workflow.

### 4.3 Key design

- **Incremental edits**: each time, the AI returns local changes to the lesson (JSON Patch) rather than rewriting the
  whole lesson, so changing one place does not break everything else.
- **Only existing building blocks**: the AI may only combine registered simulation models, auxiliary layers and step
  kinds; the model catalogue and layer catalogue are sent with each request. New physical models are still written
  by developers.
- **Versions and audit**: a new "authoring session" table stores the conversation, every version of the lesson and
  the self-check results; every generation goes into the audit log.
- **Long tasks go through the queue**: generation and automatic repair run in the Celery queue, and the frontend shows
  streaming progress without blocking the single worker.
- **Controllable cost**: uses the AI channel designated in the admin console and records the call volume of each
  session; prompts use the existing version management and can be revised in the admin console.

### 4.4 Optional phase three: let the AI build simple simulations too

Describe simple systems with a **declarative formula model** (states, parameters, differential equations, all in
whitelisted mathematical expressions); the browser and the server execute it with the same safe expression
interpreter, with no arbitrary code run. This lets the AI build new simple experiments directly in the admin console
(such as a spring oscillator or an RC circuit), with developers only reviewing. Safety and cross-side consistency need
separate verification, so this goes last.

---

## 5. Schedule (development effort is an estimate)

| Phase | Content | Effort | Output |
|---|---|---|---|
| A Teaching engine | Animation storyboards + auxiliary layers for the 8 scenes; 6 new step kinds (including safe evaluation of student formulas and cross-side consistency); challenge steps and adaptive hints; carrying results across lessons | About 25 working days | Engine usable, old lessons unaffected |
| B AI Course Studio | Authoring session table (1 migration); outline → content → self-check → auto-repair pipeline; three-column interface, version comparison, simulated student trial | About 18 working days | Conversational lesson authoring in the admin console |
| C Pilot rebuild | Use the studio to rebuild the "Gimbal PID" and "Ballistic compensation" topics (6 lessons), lessons reviewed by competition team members, small-scale student trial | About 2 weeks (including review and trial) | Evidence of whether the depth is sufficient |
| D Full rebuild | The other 6 topics (about 14 lessons) and paths | About 3 weeks (depending on review speed) | About 20 new lessons |
| E Optional | Declarative formula models | About 10 working days | AI can build simple simulations |

A and B can run in parallel; it is recommended to do D only after the trial results of C are in, to avoid reworking
14 lessons if the direction is wrong.

---

## 6. Acceptance criteria

| Dimension | Metric |
|---|---|
| Depth | First-attempt pass rate of "calculate then verify" steps ≥50% (shows calculation rather than blind trial); at least 1 student output per lesson (formula, parameter, diagnosis conclusion) |
| Ease of start | Completion rate of level-① "understand" lessons ≥70%; ≤2 minutes from entering to the first interaction |
| Learning | Knowledge mastery increase ≥40%; proportion of delivery sentences rated "acceptable" or above ≥70% |
| Authoring efficiency | ≤1 hour in the studio from brief to passing self-check for one lesson (excluding review) |
| Quality | Every published lesson reviewed by a competition team member; zero self-check errors |

---

## 7. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Deeper means harder, students drop out | Keep level ① introductory; challenge steps optional; adjust with pilot data |
| Student-written formulas create a security risk | Accept only whitelisted mathematical expressions, evaluated by a parser, never executing code; the server recomputes for judging |
| AI-generated content is inaccurate | Three gates: automatic self-check + simulated student + competition team member review; unreviewed content is invisible to students |
| Review workload for 20 lessons | Pilot 6 lessons first; feed review comments back into prompts and self-check rules, so review gets faster over time |
| Animated explanations become "watching videos" | Each animation ≤1 minute, with confirmation questions inside; act immediately after watching |
