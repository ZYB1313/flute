// @vitest-environment jsdom
/**
 * PBL 管理后台门禁：真实挂载页面与子面板，经由实际 DOM 事件走完
 * 查看 → 编辑/校验 → 审核 → 导入 → 草稿入编辑器，并核对请求与可见反馈。
 */
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

const api = vi.hoisted(() => ({
  getPblMeta: vi.fn(),
  getPblStats: vi.fn(),
  listPblMicros: vi.fn(),
  getPblMicro: vi.fn(),
  validatePblMicro: vi.fn(),
  createPblMicro: vi.fn(),
  updatePblMicro: vi.fn(),
  deletePblMicro: vi.fn(),
  reviewPblMicros: vi.fn(),
  importPblPack: vi.fn(),
  installPblStarter: vi.fn(),
  exportPblPack: vi.fn(),
  getPblTemplate: vi.fn(),
  generatePblDrafts: vi.fn(),
  listPblSimModels: vi.fn(),
  listPblSources: vi.fn(),
  createPblSource: vi.fn(),
  updatePblSource: vi.fn(),
  reviewPblSource: vi.fn(),
  deletePblSource: vi.fn(),
  listPblPaths: vi.fn(),
  savePblPath: vi.fn(),
  deletePblPath: vi.fn(),
  listPblPrompts: vi.fn(),
  addPblPrompt: vi.fn(),
  activatePblPrompt: vi.fn(),
  listPblTakedowns: vi.fn(),
  movePblTakedown: vi.fn(),
}));

vi.mock("@/api/adminPbl", async (original) => ({
  ...(await original<typeof import("@/api/adminPbl")>()),
  ...api,
}));

import type {
  PblImportReport,
  PblMeta,
  PblMicroPack,
  PblMicroRow,
  PblPathRow,
  PblPromptRow,
  PblSourceRow,
  PblStats,
  PblTakedownRow,
} from "@/api/adminPbl";
import PblImportPanel from "@/components/admin/pbl/PblImportPanel.vue";
import AdminPblView from "@/views/admin/AdminPblView.vue";

const T = (name: string): string => `[data-test="${name}"]`;

const META: PblMeta = {
  format: "flute-pbl/1",
  subjects: ["高等数学", "概率统计"],
  dimensions: [
    { value: "understand", label: "问题理解" },
    { value: "model", label: "模型构建" },
  ],
  difficulties: [
    { value: "intro", label: "入门" },
    { value: "standard", label: "标准" },
  ],
  langs: [
    { value: "zh", label: "中文" },
    { value: "en", label: "English" },
  ],
  step_kinds: [
    { value: "choice", label: "选择" },
    { value: "numeric", label: "数值" },
  ],
  source_kinds: [
    { value: "contest", label: "竞赛真题（只取题目事实）" },
    { value: "manual", label: "人工录入" },
  ],
  counts: { draft: 0, pending: 1, published: 2, archived: 0 },
  sources_pending: 1,
  cases_open: 1,
};

const STATS: PblStats = {
  days: 30,
  learners: 4,
  funnel: [
    { key: "browse", label: "逛库的人", value: 4 },
    { key: "start", label: "开始的微项目", value: 2 },
    { key: "predict", label: "写下预判", value: 2 },
    { key: "thread", label: "思路理通", value: 1 },
    { key: "complete", label: "交付完成", value: 1 },
  ],
  metrics: [
    { key: "completion", label: "单微完成率", value: 0.5, target: 0.55, better: "high", hint: "走完三幕 / 开始" },
    { key: "l4", label: "示范触发率", value: 0.1, target: 0.25, better: "low", hint: "越低越好" },
  ],
  thread: { first_pass: 1, avg_checks: 1 },
  helps: [
    { level: "L0", count: 2 },
    { level: "L4", count: 1 },
  ],
  credits: { demo: 3, demo_free: 1, review: 12 },
  micros: [
    { title: "风险预警", starts: 2, completed: 1, helps_per_run: 0.5, median_minutes: 18.2, completion: 0.5 },
  ],
  cases: [
    { title: "风险预警", prediction: "应该看均值", delivery: "噪声大的时候要看波动", at: "2026-12-19T10:00:00Z" },
  ],
};

const PACK: PblMicroPack = {
  code: "risk-flag",
  title: "风险预警",
  hook: "平均正常，为什么还会报警不断？",
  question: "只看均值，为什么筛不掉异常批次？",
  scenario_md: "一批传感器的均值正常，但少数读数噪声很大。",
  subject: "概率统计",
  dimension: "model",
  difficulty: "intro",
  lang: "zh",
  minutes: 20,
  tags: ["方差", "异常检测"],
  source: { code: "example-source", ref: "2024 年示例题" },
  knowledge: [
    { name: "方差", brief: "描述偏离均值的程度", recall_q: "方差衡量什么？", recall_a: "偏离均值的平均平方程度。" },
  ],
  thread: { intro: "把卡片排成流程。", blocks: [], expected: [] },
  steps: [{ id: "s1", kind: "numeric", title: "算方差", prompt_md: "算一算", hints: ["先求均值"] }],
  delivery: { prompt: "说说你的依据。", keywords: [["方差"]], sample: "均值相同，方差大的批次波动更大。" },
  demo_md: "",
};

const SOURCE: PblSourceRow = {
  id: "s1",
  code: "example-source",
  kind: "contest",
  kind_label: "竞赛真题（只取题目事实）",
  title: "示例来源",
  url: "https://example.org/source",
  license_spdx: "FACTS-ONLY",
  license_tier: "T2",
  attribution: "题目事实来自示例来源",
  notes: "",
  fetch_spec: {},
  review_status: "pending",
  micros: 1,
};

const MICRO: PblMicroRow = {
  id: "m1",
  code: "risk-flag",
  title: "风险预警",
  subject: "概率统计",
  dimension: "模型构建",
  difficulty: "入门",
  minutes: 20,
  knowledge: ["方差"],
  tags: ["异常检测"],
  source: "示例来源 2024 年示例题",
  source_status: "pending",
  status: "pending",
  review_note: "",
  origin: "manual",
  version: 1,
  starts: 0,
  completed: 0,
  updated_at: "2026-12-19T10:00:00Z",
};

const PATH_ROW: PblPathRow = {
  id: "p1",
  code: "probability-core",
  title: "概率核心",
  intro: "用两个问题理解方差。",
  items: ["risk-flag", "trend-decay"],
  ordinal: 1,
  published: false,
  micros: [
    { code: "risk-flag", title: "风险预警", status: "pending" },
    { code: "trend-decay", title: "趋势会骗人", status: "published" },
  ],
};

const PROMPTS: PblPromptRow[] = [
  {
    name: "pbl_coach_modeling",
    label: "建模教练",
    active: "1.0.0",
    guard: "只追问，不代答。",
    versions: [
      { version: "1.1.0", content: "新的建模教练正文，至少二十个字，稍后切到生效。", created_at: "2026-12-19T09:00:00Z", builtin: false },
      { version: "1.0.0", content: "你是建模教练，先复述学生已经想通的部分。", created_at: null, builtin: true },
    ],
  },
];

const TAKEDOWN: PblTakedownRow = {
  id: "t1",
  micro_title: "风险预警（risk-flag）",
  contact: "author@example.com",
  reason: "认为情境与我的文章高度相似。",
  status: "received",
  history: [],
  created_at: "2026-12-19T10:00:00Z",
};

const IMPORT_REPORT: PblImportReport = {
  dry_run: true,
  summary: { created: 1, updated: 0, unchanged: 0, skipped: 0, invalid: 0 },
  items: [
    { kind: "micro", code: "risk-flag", title: "风险预警", result: "created", errors: [], warnings: [] },
  ],
};

async function settle(): Promise<void> {
  await flushPromises();
  await nextTick();
  await flushPromises();
}

async function openTab(wrapper: VueWrapper, tab: string): Promise<void> {
  await wrapper.find(T(`pbl-tab-${tab}`)).trigger("click");
  await settle();
}

beforeEach(() => {
  vi.clearAllMocks();
  api.getPblMeta.mockResolvedValue(structuredClone(META));
  api.getPblStats.mockResolvedValue(structuredClone(STATS));
  api.listPblMicros.mockResolvedValue({
    items: [structuredClone(MICRO)],
    meta: { page: 1, size: 12, total: 1, pages: 1 },
  });
  api.listPblSources.mockResolvedValue({ items: [structuredClone(SOURCE)] });
  api.getPblTemplate.mockResolvedValue({ format: "flute-pbl/1", sources: [], micros: [structuredClone(PACK)], paths: [] });
  api.listPblPaths.mockResolvedValue({ items: [structuredClone(PATH_ROW)] });
  api.listPblPrompts.mockResolvedValue({ items: structuredClone(PROMPTS) });
  api.listPblTakedowns.mockResolvedValue({ items: [structuredClone(TAKEDOWN)] });
  api.validatePblMicro.mockResolvedValue({ ok: true, errors: [], warnings: [] });
  api.createPblMicro.mockResolvedValue({ ok: true, id: "m2", errors: [], warnings: [] });
  api.updatePblMicro.mockResolvedValue({ ok: true, id: "m1", errors: [], warnings: [] });
  api.reviewPblMicros.mockResolvedValue({
    results: [{ id: "m1", title: "风险预警", ok: true, reasons: [], status: "published" }],
    done: 1,
    blocked: 0,
  });
  api.createPblSource.mockResolvedValue({ ok: true, id: "s2", errors: [], warnings: [] });
  api.reviewPblSource.mockResolvedValue({ id: "s1", review_status: "approved" });
  api.savePblPath.mockResolvedValue({ ok: true, id: "p1", errors: [], warnings: [] });
  api.addPblPrompt.mockResolvedValue({ name: "pbl_coach_modeling", version: "1.2.0", active: true });
  api.activatePblPrompt.mockResolvedValue({ name: "pbl_coach_modeling", active: "1.1.0" });
  api.movePblTakedown.mockResolvedValue({ id: "t1", status: "suspended" });
  api.importPblPack
    .mockResolvedValueOnce(structuredClone(IMPORT_REPORT))
    .mockResolvedValueOnce({ ...structuredClone(IMPORT_REPORT), dry_run: false });
});

describe("AdminPblView 页面编排", () => {
  it("加载元数据与看板，顶部待办可直达对应分区", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    expect(api.getPblMeta).toHaveBeenCalledTimes(1);
    expect(api.getPblStats).toHaveBeenCalledWith(30);
    expect(wrapper.find(T("pbl-format")).text()).toContain("flute-pbl/1");
    expect(wrapper.find(T("pbl-signal-micros")).text()).toContain("1");
    expect(wrapper.find(T("pbl-signal-sources")).text()).toContain("1");
    expect(wrapper.find(T("pbl-signal-cases")).text()).toContain("1");
    const overview = wrapper.find(T("pbl-overview"));
    expect(overview.text()).toContain("单微完成率");
    expect(overview.text()).toContain("50%");
    expect(overview.text()).toContain("风险预警");
    await wrapper.find(T("pbl-signal-micros")).trigger("click");
    await settle();
    expect(api.listPblMicros).toHaveBeenCalled();
    expect(wrapper.find(T("pbl-micro-panel")).text()).toContain("风险预警");
    wrapper.unmount();
  });

  it("元数据失败给出可重试错误态，重试后恢复", async () => {
    api.getPblMeta.mockRejectedValueOnce(new Error("网络不可用"));
    const wrapper = mount(AdminPblView);
    await settle();
    expect(wrapper.find('[role="alert"]').text()).toContain("网络不可用");
    expect(wrapper.find(T("pbl-meta-retry")).exists()).toBe(true);
    await wrapper.find(T("pbl-meta-retry")).trigger("click");
    await settle();
    expect(wrapper.find(T("pbl-overview")).exists()).toBe(true);
    wrapper.unmount();
  });

  it("八个分区都能打开，不出现运行时错误", async () => {
    api.listPblPrompts.mockResolvedValue({ items: structuredClone(PROMPTS) });
    const wrapper = mount(AdminPblView);
    await settle();
    for (const tab of ["micros", "sources", "drafts", "paths", "prompts", "transfer", "takedowns", "overview"]) {
      await openTab(wrapper, tab);
      expect(wrapper.find(`#pbl-panel-${tab}`).exists()).toBe(true);
    }
    expect(api.listPblTakedowns).toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("微项目审核与校样", () => {
  it("待审核行可发布，并刷新看板计数", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "micros");
    const row = wrapper.find(T("pbl-micro-row"));
    expect(row.text()).toContain("待审核");
    expect(row.text()).toContain("方差");
    await wrapper.find(T("pbl-micro-publish-risk-flag")).trigger("click");
    await settle();
    expect(api.reviewPblMicros).toHaveBeenCalledWith({ ids: ["m1"], action: "publish", note: undefined });
    expect(wrapper.find(T("pbl-micro-flash")).text()).toContain("已发布");
    expect(api.getPblMeta).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("退回必须写备注并二次确认；不写备注不发请求", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "micros");
    const button = wrapper.find(T("pbl-micro-reject-risk-flag"));
    await button.trigger("click");
    expect(button.text()).toContain("确认退回修改");
    expect(api.reviewPblMicros).not.toHaveBeenCalled();
    await button.trigger("click");
    await settle();
    expect(wrapper.find(T("pbl-micro-error")).text()).toContain("审核备注");
    expect(api.reviewPblMicros).not.toHaveBeenCalled();
    await wrapper.find(T("pbl-review-note")).setValue("第 3 步提示直接给了答案，请改成反问。");
    await button.trigger("click");
    await settle();
    expect(api.reviewPblMicros).toHaveBeenCalledWith({
      ids: ["m1"],
      action: "reject",
      note: "第 3 步提示直接给了答案，请改成反问。",
    });
    wrapper.unmount();
  });

  it("新建：从模板带入结构，修改标题，先校验再保存进入待审核", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "micros");
    await wrapper.find(T("pbl-micro-new")).trigger("click");
    await settle();
    expect(api.getPblTemplate).toHaveBeenCalled();
    expect(wrapper.find(T("pbl-editor")).exists()).toBe(true);
    const code = (wrapper.find(T("pbl-editor-code")).element as HTMLInputElement).value;
    expect(code).toMatch(/^new-micro-/);
    await wrapper.find(T("pbl-editor-title")).setValue("我的新微项目");
    await wrapper.find(T("pbl-editor-validate")).trigger("click");
    await settle();
    expect(api.validatePblMicro).toHaveBeenCalled();
    expect(wrapper.find(T("pbl-editor-notice")).text()).toContain("校验通过");
    await wrapper.find(T("pbl-editor-save")).trigger("click");
    await settle();
    expect(api.createPblMicro).toHaveBeenCalled();
    const sent = api.createPblMicro.mock.calls[0]?.[0] as PblMicroPack;
    expect(sent.title).toBe("我的新微项目");
    expect(sent.tags).toEqual([]);
    expect(sent.code).toBe(code);
    expect(wrapper.find(T("pbl-editor")).exists()).toBe(false);
    expect(wrapper.find(T("pbl-micro-flash")).text()).toContain("待审核");
    expect(api.getPblMeta).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("校验失败列出错误并阻止保存；坏 JSON 不发请求", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "micros");
    await wrapper.find(T("pbl-micro-new")).trigger("click");
    await settle();
    api.validatePblMicro.mockResolvedValueOnce({
      ok: false,
      errors: ["title：不能为空", "steps：至少要有一步"],
      warnings: [],
    });
    await wrapper.find(T("pbl-editor-save")).trigger("click");
    await settle();
    expect(wrapper.find(T("pbl-editor-errors")).text()).toContain("title：不能为空");
    expect(wrapper.find(T("pbl-editor-errors")).text()).toContain("steps：至少要有一步");
    expect(api.createPblMicro).not.toHaveBeenCalled();
    api.validatePblMicro.mockClear();
    await wrapper.find(T("pbl-editor-content")).setValue("{ 这不是 JSON");
    await wrapper.find(T("pbl-editor-save")).trigger("click");
    await settle();
    expect(api.validatePblMicro).not.toHaveBeenCalled();
    expect(wrapper.find(T("pbl-editor-errors")).text()).toContain("JSON 无法解析");
    wrapper.unmount();
  });

  it("编辑已有微项目加载完整作者内容并用 PUT 保存", async () => {
    api.getPblMicro.mockResolvedValue({
      id: "m1",
      status: "pending",
      version: 2,
      origin: "manual",
      review_note: "",
      pack: structuredClone(PACK),
      warnings: [],
      blockers: ["绑定的内容源尚未审核通过"],
    });
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "micros");
    await wrapper.find(T("pbl-micro-edit-risk-flag")).trigger("click");
    await settle();
    expect(api.getPblMicro).toHaveBeenCalledWith("m1");
    expect(wrapper.find(T("pbl-editor-errors")).text()).toContain("内容源尚未审核通过");
    expect((wrapper.find(T("pbl-editor-code")).element as HTMLInputElement).disabled).toBe(true);
    await wrapper.find(T("pbl-editor-hook")).setValue("换一个更具体的钩子");
    await wrapper.find(T("pbl-editor-save")).trigger("click");
    await settle();
    expect(api.updatePblMicro).toHaveBeenCalled();
    const [id, sent] = api.updatePblMicro.mock.calls[0] as [string, PblMicroPack];
    expect(id).toBe("m1");
    expect(sent.hook).toBe("换一个更具体的钩子");
    expect(sent.code).toBe("risk-flag");
    wrapper.unmount();
  });
});

describe("内容源与批量导入", () => {
  it("手工登记内容源，提交字段进入 create，成功后刷新", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "sources");
    expect(wrapper.find(T("pbl-source-row")).text()).toContain("待审核");
    await wrapper.find(T("pbl-source-new")).trigger("click");
    await wrapper.find(T("pbl-source-code")).setValue("cumcm-2024-c");
    await wrapper.find(T("pbl-source-title")).setValue("2024 国赛 C 题");
    await wrapper.find(T("pbl-source-url")).setValue("https://example.org/cumcm-2024-c");
    await wrapper.find(T("pbl-source-attribution")).setValue("题目事实来自 2024 国赛 C 题，情境已改写");
    await wrapper.find(T("pbl-source-notes")).setValue("只登记事实与结构，未复制题面。");
    await wrapper.find("form").trigger("submit");
    await settle();
    expect(api.createPblSource).toHaveBeenCalled();
    const spec = api.createPblSource.mock.calls[0]?.[0] as Record<string, unknown>;
    expect(spec).toMatchObject({
      code: "cumcm-2024-c",
      kind: "manual",
      title: "2024 国赛 C 题",
      url: "https://example.org/cumcm-2024-c",
      license_tier: "T2",
      license_spdx: "FACTS-ONLY",
    });
    expect(spec.fetch_spec).toEqual({});
    expect(wrapper.find(T("pbl-source-flash")).text()).toContain("待审核");
    expect(wrapper.find(T("pbl-source-flash")).text()).not.toContain("undefined");
    wrapper.unmount();
  });

  it("内容源通过审核调用 review，驳回要求备注并二次确认", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "sources");
    await wrapper.find(T("pbl-source-approve-example-source")).trigger("click");
    await settle();
    expect(api.reviewPblSource).toHaveBeenCalledWith("s1", { action: "approve", note: undefined });
    api.reviewPblSource.mockClear();
    const reject = wrapper.find(T("pbl-source-reject-example-source"));
    await reject.trigger("click");
    expect(reject.text()).toContain("确认驳回");
    await wrapper.find(T("pbl-source-review-note")).setValue("链接打不开，请补官方链接。");
    await reject.trigger("click");
    await settle();
    expect(api.reviewPblSource).toHaveBeenCalledWith("s1", {
      action: "reject",
      note: "链接打不开，请补官方链接。",
    });
    wrapper.unmount();
  });

  it("导入必须先填模板、干跑，之后才能写入同一份内容", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "transfer");
    expect(wrapper.find(T("pbl-import-write")).attributes("disabled")).toBeDefined();
    await wrapper.find(T("pbl-import-template")).trigger("click");
    await settle();
    const textarea = wrapper.find(T("pbl-import-text"));
    expect((textarea.element as HTMLTextAreaElement).value).toContain("risk-flag");
    expect(wrapper.find(T("pbl-import-write")).attributes("disabled")).toBeDefined();
    await wrapper.find(T("pbl-import-dry")).trigger("click");
    await settle();
    expect(api.importPblPack).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ dry_run: true, update: false, payload: expect.objectContaining({ format: "flute-pbl/1" }) }),
    );
    expect(wrapper.find(T("pbl-import-panel")).text()).toContain("干跑报告");
    expect(wrapper.find(T("pbl-import-items")).text()).toContain("风险预警");
    expect(wrapper.find(T("pbl-import-write")).attributes("disabled")).toBeUndefined();
    await wrapper.find(T("pbl-import-write")).trigger("click");
    await settle();
    expect(api.importPblPack).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ dry_run: false, update: false }),
    );
    expect(wrapper.find(T("pbl-import-flash")).text()).toContain("待审核");
    expect(api.getPblMeta).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("干跑后修改 JSON 会让写入按钮重新禁用，避免写错版本", async () => {
    const wrapper = mount(PblImportPanel, { props: { meta: META } });
    await wrapper.find(T("pbl-import-template")).trigger("click");
    await settle();
    await wrapper.find(T("pbl-import-dry")).trigger("click");
    await settle();
    expect((wrapper.find(T("pbl-import-write")).element as HTMLButtonElement).disabled).toBe(false);
    await wrapper.find(T("pbl-import-text")).setValue('{"micros":[]}');
    await settle();
    expect((wrapper.find(T("pbl-import-write")).element as HTMLButtonElement).disabled).toBe(true);
    wrapper.unmount();
  });
});

describe("路径、提示词、投诉与 AI 草稿", () => {
  it("编辑路径并把表单改变提交给 savePath", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "paths");
    expect(wrapper.find(T("pbl-path-row")).text()).toContain("趋势会骗人");
    await wrapper.find(T("pbl-path-edit-probability-core")).trigger("click");
    const title = wrapper.find(T("pbl-path-title"));
    await title.setValue("概率核心 · 修订");
    await wrapper.find(T("pbl-path-items")).setValue("risk-flag\ntrend-decay\nrisk-flag");
    await wrapper.find(T("pbl-path-published")).setValue(true);
    await wrapper.find("form").trigger("submit");
    await settle();
    expect(api.savePblPath).toHaveBeenCalledWith({
      code: "probability-core",
      title: "概率核心 · 修订",
      intro: "用两个问题理解方差。",
      items: ["risk-flag", "trend-decay"],
      ordinal: 1,
      published: true,
    });
    expect(wrapper.find(T("pbl-path-flash")).text()).toContain("已保存");
    wrapper.unmount();
  });

  it("提示词可切换历史版本，也能新增版本并立即生效", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "prompts");
    expect(wrapper.text()).toContain("安全守卫");
    await wrapper.find(T("pbl-prompt-activate-1.1.0")).trigger("click");
    await settle();
    expect(api.activatePblPrompt).toHaveBeenCalledWith("pbl_coach_modeling", "1.1.0");
    await wrapper.find(T("pbl-prompt-version")).setValue("1.2.0");
    await wrapper.find(T("pbl-prompt-content")).setValue("新的建模教练提示词：先复述学生已经想通的部分，再问一个更小的问题。");
    expect((wrapper.find(T("pbl-prompt-add")).element as HTMLButtonElement).disabled).toBe(false);
    await wrapper.find("form").trigger("submit");
    await settle();
    expect(api.addPblPrompt).toHaveBeenCalledWith("pbl_coach_modeling", {
      version: "1.2.0",
      content: "新的建模教练提示词：先复述学生已经想通的部分，再问一个更小的问题。",
      activate: true,
    });
    wrapper.unmount();
  });

  it("投诉推进要求备注并二次确认，随后带上状态与备注提交", async () => {
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "takedowns");
    const action = wrapper.find(T("pbl-takedown-suspended-t1"));
    await action.trigger("click");
    await settle();
    expect(wrapper.find(T("pbl-takedown-error")).text()).toContain("处理备注");
    expect(api.movePblTakedown).not.toHaveBeenCalled();
    const note = wrapper.find(T("pbl-takedown-note-t1"));
    await note.setValue("已核对举报材料，先下架并进入复核。");
    await action.trigger("click");
    expect(action.text()).toContain("再点一次");
    await action.trigger("click");
    await settle();
    expect(api.movePblTakedown).toHaveBeenCalledWith("t1", {
      status: "suspended",
      note: "已核对举报材料，先下架并进入复核。",
    });
    expect(api.getPblMeta).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("AI 草稿需要足够的事实摘要；生成的草稿可打开校样编辑器且尚未入库", async () => {
    const draft = structuredClone(PACK);
    draft.code = "draft-noise";
    draft.title = "AI 草稿：噪声里的异常";
    api.generatePblDrafts.mockResolvedValue({
      items: [{ pack: draft, errors: [], warnings: ["题面仍需人工改写"] }],
      reason: "",
    });
    const wrapper = mount(AdminPblView);
    await settle();
    await openTab(wrapper, "drafts");
    const brief = "一批传感器均值正常但少数读数噪声很大，要判断哪些批次需要复检，并说明只看均值为什么会漏报。";
    await wrapper.find(T("pbl-draft-brief")).setValue(brief);
    await wrapper.find(T("pbl-draft-count")).setValue("1");
    await wrapper.find("form").trigger("submit");
    await settle();
    expect(api.generatePblDrafts).toHaveBeenCalledWith({
      brief,
      count: 1,
      source_code: undefined,
      source_ref: undefined,
    });
    expect(wrapper.find(T("pbl-draft-item")).text()).toContain("题面仍需人工改写");
    expect(api.createPblMicro).not.toHaveBeenCalled();
    await wrapper.find(T("pbl-draft-edit-0")).trigger("click");
    await settle();
    expect(wrapper.find(T("pbl-editor")).exists()).toBe(true);
    expect((wrapper.find(T("pbl-editor-code")).element as HTMLInputElement).value).toBe("draft-noise");
    expect(wrapper.find(T("pbl-editor-warnings")).text()).toContain("AI 草稿");
    expect(api.createPblMicro).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
