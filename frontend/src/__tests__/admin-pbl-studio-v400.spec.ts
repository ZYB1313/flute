/**
 * v4.0.0 AI 课程工作室（前端）：会话列表、大纲确认、内容块改动高亮与逐块取回、时间线对比、
 * 快捷指令、轮询进度、保存；以及编辑器里的「全部步骤预览」。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/adminPbl", () => ({
  listStudioSessions: vi.fn(),
  createStudioSession: vi.fn(),
  importStudioPack: vi.fn(),
  getStudioSession: vi.fn(),
  getStudioRevision: vi.fn(),
  confirmStudioOutline: vi.fn(),
  retryStudioOutline: vi.fn(),
  sendStudioMessage: vi.fn(),
  simulateStudioStudent: vi.fn(),
  revertStudio: vi.fn(),
  editStudio: vi.fn(),
  branchStudio: vi.fn(),
  saveStudio: vi.fn(),
  deleteStudio: vi.fn(),
  previewPblSteps: vi.fn(),
}));

import * as api from "@/api/adminPbl";
import PblStepPreview from "@/components/admin/pbl/PblStepPreview.vue";
import PblStudioPanel from "@/components/admin/pbl/PblStudioPanel.vue";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const m = api as unknown as Record<string, ReturnType<typeof vi.fn<(...a: any[]) => any>>>;

const PACK_V1 = {
  code: "x",
  title: "第一版",
  scenario_md: "情境",
  knowledge: [],
  thread: { blocks: [] },
  steps: [{ id: "s1", kind: "explain", title: "动画" }, { id: "s2", kind: "calc_verify", title: "先算" }],
  delivery: {},
};
const PACK_V2 = { ...PACK_V1, title: "第二版", steps: [PACK_V1.steps[0], { id: "s2", kind: "predict", title: "预测" }] };

function session(over: Record<string, unknown> = {}) {
  return {
    id: "sess-1",
    title: "云台课",
    brief: "教 PID",
    domain: "engineering",
    status: "ready",
    busy: false,
    progress: {},
    outline: {},
    current_revision: 2,
    saved_micro_id: null,
    pack: PACK_V2,
    report: { ok: true, errors: [], warnings: [] },
    revisions: [
      { n: 1, source: "ai", note: "按大纲生成", ok: true, errors: 0, created_at: "" },
      { n: 2, source: "ai", note: "改成预测题", ok: true, errors: 0, created_at: "" },
    ],
    messages: [
      { role: "user", content: "教 PID", revision_n: null, created_at: "" },
      { role: "student", content: "第 2 步看不懂", revision_n: 2, created_at: "" },
    ],
    ...over,
  };
}

beforeEach(() => {
  Object.values(m).forEach((fn) => fn.mockReset());
  m.listStudioSessions.mockResolvedValue({ items: [{ id: "sess-1", title: "云台课", status: "ready", busy: false, current_revision: 2, updated_at: "" }] });
  m.getStudioSession.mockResolvedValue(session());
  m.getStudioRevision.mockResolvedValue({ n: 1, pack: PACK_V1, report: { ok: true, errors: [], warnings: [] }, patch: {} });
  m.previewPblSteps.mockResolvedValue({ ok: true, errors: [], warnings: [], steps: [] });
});

afterEach(() => {
  vi.useRealTimers();
});

async function openSession() {
  const wrapper = mount(PblStudioPanel);
  await flushPromises();
  await wrapper.find(".studio__row").trigger("click");
  await flushPromises();
  return wrapper;
}

describe("AI course studio", () => {
  it("lists sessions and starts a new one from a brief", async () => {
    m.createStudioSession.mockResolvedValue(session({ status: "outline", busy: true, current_revision: 0, pack: null, revisions: [] }));
    const wrapper = mount(PblStudioPanel);
    await flushPromises();
    expect(wrapper.text()).toContain("云台课");
    await wrapper.find('[data-test="pbl-studio-brief"]').setValue("教大一学生麦轮底盘为什么能斜着走");
    await wrapper.find('[data-test="pbl-studio-start"]').trigger("click");
    await flushPromises();
    expect(m.createStudioSession).toHaveBeenCalledWith("教大一学生麦轮底盘为什么能斜着走");
    expect(wrapper.find('[data-test="pbl-studio-progress"]').exists()).toBe(true);
  });

  it("highlights changed blocks, takes one back, and compares revisions", async () => {
    m.editStudio.mockResolvedValue(session());
    const wrapper = await openSession();
    const changed = wrapper.findAll(".studio__block--changed").map((b) => b.text());
    expect(changed.some((t) => t.includes("第 2 步"))).toBe(true);
    expect(changed.some((t) => t.includes("第 1 步"))).toBe(false);
    await wrapper.find('[data-test="pbl-studio-block-_steps_1"] button').trigger("click");
    await flushPromises();
    expect(m.editStudio).toHaveBeenCalledWith("sess-1", { block_from: 1, block_path: "/steps/1" });
    await wrapper.findAll(".studio__acts button")[0].trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="pbl-studio-compare"]').text()).toContain("calc_verify");
    expect(wrapper.find('[data-test="pbl-studio-student"]').text()).toContain("第 2 步看不懂");
  });

  it("sends quick-action chips and polls while the AI works", async () => {
    vi.useFakeTimers();
    m.sendStudioMessage.mockResolvedValue(session({ busy: true, progress: { text: "AI 正在改…" } }));
    const wrapper = await openSession();
    const chip = wrapper.findAll(".studio__chips button").find((b) => b.text() === "加一道故障诊断")!;
    await chip.trigger("click");
    await flushPromises();
    expect(m.sendStudioMessage).toHaveBeenCalledWith("sess-1", "加一道故障诊断");
    expect(wrapper.find('[data-test="pbl-studio-progress"]').text()).toContain("AI 正在改");
    m.getStudioSession.mockResolvedValue(session({ busy: false, current_revision: 3 }));
    const before = m.getStudioSession.mock.calls.length;
    await vi.advanceTimersByTimeAsync(2100);
    await flushPromises();
    expect(m.getStudioSession.mock.calls.length).toBeGreaterThan(before);
  });

  it("confirms an edited outline", async () => {
    m.getStudioSession.mockResolvedValue(session({ status: "outline", pack: null, current_revision: 0, revisions: [], outline: { steps: [] } }));
    m.confirmStudioOutline.mockResolvedValue(session({ status: "drafting", busy: true }));
    const wrapper = await openSession();
    await wrapper.find('[data-test="pbl-studio-outline"]').setValue('{"steps":[{"kind":"explain"}]}');
    await wrapper.find('[data-test="pbl-studio-confirm"]').trigger("click");
    await flushPromises();
    expect(m.confirmStudioOutline).toHaveBeenCalledWith("sess-1", { steps: [{ kind: "explain" }] });
  });

  it("loads the student preview by itself and shows how many parts are written", async () => {
    const wrapper = await openSession();
    expect(m.previewPblSteps).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[data-test="pbl-step-preview"]').exists()).toBe(true);
    m.getStudioSession.mockResolvedValue(
      session({ status: "drafting", busy: true, pack: null, report: null, current_revision: 0, revisions: [], progress: { text: "AI 正在写第 3 步，共 5 步…", done: 3, total: 6 } }),
    );
    const writing = await openSession();
    expect(writing.findAll(".studio__bar i")).toHaveLength(6);
    expect(writing.findAll(".studio__bar .is-done")).toHaveLength(3);
    expect(writing.text()).toContain("全文写好后");
  });

  it("explains a broken outline in plain words", async () => {
    m.getStudioSession.mockResolvedValue(session({ status: "outline", pack: null, current_revision: 0, revisions: [], outline: { steps: [] } }));
    const wrapper = await openSession();
    await wrapper.find('[data-test="pbl-studio-outline"]').setValue('{"steps":[}');
    await wrapper.find('[data-test="pbl-studio-confirm"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="alert"]').text()).toContain("大纲的 JSON 格式不对");
    expect(m.confirmStudioOutline).not.toHaveBeenCalled();
  });

  it("saves only a clean revision and reports the micro", async () => {
    m.saveStudio.mockResolvedValue({ micro_id: "micro-9", session: session({ status: "saved" }) });
    const wrapper = await openSession();
    await wrapper.find('[data-test="pbl-studio-save"]').trigger("click");
    await flushPromises();
    expect(wrapper.emitted("saved")?.[0]).toEqual(["micro-9"]);
    expect(wrapper.text()).toContain("审核队列");
    m.getStudioSession.mockResolvedValue(session({ report: { ok: false, errors: ["steps[2]：题目会做不出来"], warnings: [] } }));
    const dirty = await openSession();
    expect((dirty.find('[data-test="pbl-studio-save"]').element as HTMLButtonElement).disabled).toBe(true);
    expect(dirty.text()).toContain("题目会做不出来");
  });
});

describe("step preview (editor and studio)", () => {
  it("renders every returned step with the learner's input and the reference", async () => {
    m.previewPblSteps.mockResolvedValue({
      ok: true,
      errors: [],
      warnings: [],
      steps: [
        {
          face: {
            id: "s1", kind: "calc_verify", title: "先算", prompt_md: "算 Kp", block_title: "", hint_levels: 4,
            model: "gimbal_pid", fixed: {}, params: [{ id: "kp", label: "Kp", unit: "", min: 0, max: 120, step: 1, start: 0 }],
            goals: [], metrics: [], optional: true,
          },
          answer_md: "**一组正确的数**\n\n- Kp：41.8",
        },
      ],
    });
    const wrapper = mount(PblStepPreview, { props: { build: () => ({ code: "x" }) as never } });
    await wrapper.find('[data-test="pbl-step-preview-run"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="pbl-step-preview-s1"]').text()).toContain("先算再验");
    expect(wrapper.find('[data-test="pbl-calc-kp"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("挑战");
    expect(wrapper.text()).toContain("41.8");
  });
});
