/**
 * 自建库（v1.3）的前端接线测试。
 *
 * 为什么测这些
 * ------------
 * 站主对入口有很具体的形状要求：**始终排在列表最前**、**与其他书按钮同形状**、
 * **加号图标**、**不加液态玻璃效果**。这些是 typecheck/build 看不见的装配细节，
 * 只能挂载真实组件断言 DOM。
 *
 * 另外三条是产品硬要求：解析页必须有**合规声明**、失败必须**说明原因并给重试按钮**、
 * 帮助必须是**站内圆形问号按钮**打开的弹窗（不是外链、不是下载）。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

vi.mock("@/api/selfBuild", () => ({
  STAGE_LABELS: {
    uploaded: "已上传，准备解析",
    splitting: "正在检查页数并拆分",
    parsing: "正在解析 PDF（这一步最耗时）",
    merging: "正在合并正文与图片",
    building: "正在生成学习笔记",
    importing: "正在建库",
    done: "已完成",
  },
  fetchQuota: vi.fn(),
  fetchJobs: vi.fn(),
  fetchJob: vi.fn(),
  uploadPdf: vi.fn(),
  uploadFiles: vi.fn(),
  retryJob: vi.fn(),
  cancelJob: vi.fn(),
  isTerminal: (job: { status: string }) =>
    job.status === "success" || job.status === "failed" || job.status === "cancelled",
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "quaternary", "disabled", "loading"],
    emits: ["click"],
    template:
      '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NProgress: {
    name: "NProgress",
    props: ["percentage", "type", "height", "indicatorPlacement"],
    template: '<div class="stub-progress" :data-percentage="percentage" />',
  },
  NModal: {
    name: "NModal",
    props: ["show", "title", "preset", "bordered", "size"],
    emits: ["update:show"],
    template:
      '<div v-if="show" class="stub-modal" :data-title="title"><slot /></div>',
  },
}));

vi.mock("@/api/shop", () => ({
  fetchShopOverview: vi.fn(),
}));

// V2.1.1：首页首屏大卡挂载即拉 GET /solve/recent。默认空三区；
// 补导出纪律：solve store 顶层 import 的全部函数都要存在。
vi.mock("@/api/solve", () => ({
  fetchSolveRecent: vi
    .fn()
    .mockResolvedValue({ problems: [], attempts: [], error_items: [] }),
  fetchSolveProblems: vi.fn(),
  checkSolveExpressions: vi.fn(),
  createSolveAttempt: vi.fn(),
  submitSolveStep: vi.fn(),
  completeSolveAttempt: vi.fn(),
  fetchSolveErrorItems: vi.fn(),
  solveErrorStep1: vi.fn(),
  solveErrorStep3: vi.fn(),
  restartSolveErrorItem: vi.fn(),
  streamSolveExplanation: vi.fn(),
  fetchSolveTrialQuota: vi.fn(),
  generateSolveCorrection: vi.fn(),
  generateSolveProblem: vi.fn(),
  fetchSolveHint: vi.fn(),
  fetchSolveErrorHint: vi.fn(),
  revealSolveSteps: vi.fn(),
  skipSolveStep: vi.fn(),
  submitSolveIdea: vi.fn(),
  // V2.2.1（需求③）：改错末步 AI 填写（补导出纪律）。
  fetchSolveCorrectAssist: vi.fn(),
}));

import HomeView from "@/views/HomeView.vue";
import SelfBuildView from "@/views/SelfBuildView.vue";
import * as api from "@/api/selfBuild";
import * as shopApi from "@/api/shop";
import { ApiError } from "@/api/client";
import { useReaderStore } from "@/stores/reader";

const push = vi.fn();
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }),
}));

const QUOTA = {
  lifetime_pages: 1500,
  bonus_pages: 0,
  used_pages: 0,
  remaining_pages: 1500,
  month_used: 0,
  month_cap: 500,
  month_remaining: 500,
  enabled: true,
  max_upload_mb: 60,
  split_pages: 200,
};

function job(overrides: Record<string, unknown> = {}) {
  return {
    id: "j1",
    title: "我的教材",
    filename: "book.pdf",
    space_id: null,
    space_slug: null,
    page_count: 120,
    part_count: 1,
    stage: "parsing",
    progress: 40,
    status: "running",
    error_code: "",
    error_detail: "",
    retry_count: 0,
    charged_pages: 0,
    parts: [],
    report: {},
    created_at: null,
    ...overrides,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(api.fetchQuota).mockResolvedValue(QUOTA as never);
  vi.mocked(api.fetchJobs).mockResolvedValue([] as never);
});

describe("首页自建库入口（站主的形状要求）", () => {
  function mountHome(spaces: unknown[] = []) {
    const store = useReaderStore();
    store.spaces = spaces as never;
    store.spacesLoading = false;
    return mount(HomeView);
  }

  it("入口始终排在列表最前", () => {
    const wrapper = mountHome([
      { id: "s1", slug: "math", name: "高等数学", description: "", visibility: "licensed", node_count: 12 },
    ]);
    const cards = wrapper.findAll(".space-card");
    expect(cards.length).toBe(2);
    expect(cards[0]!.classes()).toContain("space-card--create");
    expect(cards[0]!.text()).toContain("自建库");
    expect(cards[1]!.text()).toContain("高等数学");
    wrapper.unmount();
  });

  it("没有授权书时入口仍在（新用户正需要它）", () => {
    const wrapper = mountHome([]);
    expect(wrapper.find(".space-card--create").exists()).toBe(true);
    // 空态提示降级为列表下方说明，不再整页替换掉入口。
    expect(wrapper.text()).toContain("暂无站长提供的知识库");
    wrapper.unmount();
  });

  it("与其他书卡片同形状：复用 space-card 几何类", () => {
    const wrapper = mountHome([
      { id: "s1", slug: "math", name: "高数", description: "", visibility: "licensed", node_count: 1 },
    ]);
    const [create, book] = wrapper.findAll(".space-card");
    expect(create!.classes()).toContain("space-card");
    expect(book!.classes()).toContain("space-card");
    // 同结构：图标位 + 正文 + 箭头
    expect(create!.find(".space-card__body").exists()).toBe(true);
    expect(create!.find(".space-card__arrow").exists()).toBe(true);
    wrapper.unmount();
  });

  it("用加号图标，且不引入液态玻璃组件", () => {
    const wrapper = mountHome([]);
    const create = wrapper.find(".space-card--create");
    expect(create.find(".space-card__plus").exists()).toBe(true);
    // 加号路径：一横一竖
    expect(create.find(".space-card__plus svg path").attributes("d")).toContain("M12 5v14");
    // GlassIcon 渲染 .gi__glass；入口卡片内不得出现。
    expect(create.find(".gi__glass").exists()).toBe(false);
    wrapper.unmount();
  });

  it("点击入口跳转自建库页", async () => {
    const wrapper = mountHome([]);
    await wrapper.find(".space-card--create").trigger("click");
    expect(push).toHaveBeenCalledWith({ name: "self-build" });
    wrapper.unmount();
  });

  it("V2.0.4：说明文字压缩成短句，不再撑破卡片", () => {
    const wrapper = mountHome([]);
    const desc = wrapper.find(".space-card--create .space-card__desc");
    expect(desc.text()).toBe("上传文档，一键建成专属知识库");
    // 长文件类型清单从按钮说明里移除（无障碍标签同步压缩）。
    expect(desc.text()).not.toContain("Markdown");
    expect(
      wrapper.find(".space-card--create").attributes("aria-label"),
    ).not.toContain("Markdown");
    wrapper.unmount();
  });
});

describe("自建库页：合规声明与帮助", () => {
  it("解析页醒目声明严禁违规内容、平台仅解析", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const notice = wrapper.find(".sb__notice");
    expect(notice.exists()).toBe(true);
    expect(notice.text()).toContain("严禁上传");
    expect(notice.text()).toContain("仅提供文档格式解析");
    expect(notice.text()).toContain("不参与内容创作");
    wrapper.unmount();
  });

  it("圆形问号帮助按钮打开站内指南弹窗", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const help = wrapper.find(".sb__help");
    expect(help.exists()).toBe(true);
    expect(help.attributes("aria-label")).toContain("操作指南");
    expect(wrapper.find(".stub-modal").exists()).toBe(false);

    await help.trigger("click");
    await nextTick();
    const modal = wrapper.find(".stub-modal");
    expect(modal.exists()).toBe(true);
    expect(modal.attributes("data-title")).toBe("自建库操作指南");
    const guide = wrapper.find(".sb__guide").text();
    expect(guide).toContain("三步就能用");
    expect(guide).toContain("不扣页数");
    expect(guide).toContain("只有你自己能看到");
    wrapper.unmount();
  });

  it("展示终身与本月额度，并说明失败不扣页数", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const quota = wrapper.find(".sb__quota");
    expect(quota.text()).toContain("1500");
    expect(quota.text()).toContain("500");
    // v1.4：文案改为 Credits 口径，但「失败与重试不扣」这条承诺必须仍在。
    expect(quota.text()).toContain("失败与重试不扣");
    expect(quota.text()).toContain("Credits");
    wrapper.unmount();
  });

  it("试用态额度接口被守卫拦截时余额读订阅钱包而非0（1.2.1 需求7）", async () => {
    vi.mocked(api.fetchQuota).mockRejectedValue(
      new ApiError("试用期间自建库锁定", 40312, null, 403),
    );
    vi.mocked(shopApi.fetchShopOverview).mockResolvedValue({
      wallet: { balance: 15000 },
    } as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const badge = wrapper.find('[data-test="sb-credits"]');
    expect(badge.exists()).toBe(true);
    expect(badge.text()).toContain("15000");
    expect(badge.text()).not.toContain(">0<");
    wrapper.unmount();
  });
});

describe("自建库页：文件类型校验与多选（1.2.1 任务五/五b）", () => {
  /** 模拟选文件：直接给 input 塞 File（可多个）并触发 change。 */
  async function pick(wrapper: ReturnType<typeof mount>, ...names: string[]) {
    const input = wrapper.find("input[type='file']");
    const files = names.map(
      (name) => new File([new Uint8Array(8)], name, { type: "application/octet-stream" }),
    );
    Object.defineProperty(input.element, "files", { value: files, configurable: true });
    await input.trigger("change");
    await flushPromises();
  }

  it("接受 .pptx 并默认书名去扩展名", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "高数讲义.pptx");
    expect(wrapper.find(".sb__error").exists()).toBe(false);
    expect(wrapper.text()).toContain("高数讲义.pptx");
    const title = wrapper.find(".sb__input");
    expect((title.element as HTMLInputElement).value).toBe("高数讲义");
    wrapper.unmount();
  });

  it("老版 .ppt 也被接受（任务五b：本地解析）", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "老讲义.ppt");
    expect(wrapper.find(".sb__error").exists()).toBe(false);
    expect(wrapper.text()).toContain("老讲义.ppt");
    wrapper.unmount();
  });

  it("其他类型仍拒绝且文案含 pptx", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "笔记.txt");
    expect(wrapper.find(".sb__error").text()).toContain(".pptx");
    wrapper.unmount();
  });

  it("上传控件 multiple 且 accept 含 .pptx 与 .ppt", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const input = wrapper.find("input[type='file']");
    expect(input.attributes("multiple")).toBeDefined();
    expect(input.attributes("accept")).toContain(".pptx");
    expect(input.attributes("accept")).toContain(".ppt");
    wrapper.unmount();
  });

  it("多选按选择顺序入列表，顺序说明就位", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "第一章.pptx", "第二章.ppt", "第三章.pdf");
    const items = wrapper.findAll(".sb__file-item");
    expect(items.length).toBe(3);
    expect(items[0].text()).toContain("第一章.pptx");
    expect(items[1].text()).toContain("第二章.ppt");
    expect(items[2].text()).toContain("第三章.pdf");
    expect(wrapper.find("[data-test='sb-order-hint']").text()).toContain("按学习顺序");
    wrapper.unmount();
  });

  it("上移/下移/移除真的改变列表顺序", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "A.pdf", "B.pdf", "C.pdf");
    // 把 C 上移一位 → A C B
    await wrapper.find("[data-test='sb-file-up-2']").trigger("click");
    let names = wrapper.findAll(".sb__file-name").map((n) => n.text());
    expect(names[0]).toContain("A.pdf");
    expect(names[1]).toContain("C.pdf");
    expect(names[2]).toContain("B.pdf");
    // 移除中间的 C → A B
    await wrapper.find("[data-test='sb-file-remove-1']").trigger("click");
    names = wrapper.findAll(".sb__file-name").map((n) => n.text());
    expect(names.length).toBe(2);
    expect(names[1]).toContain("B.pdf");
    wrapper.unmount();
  });

  it("提交按列表顺序调用 uploadFiles", async () => {
    vi.mocked(api.uploadFiles).mockResolvedValue(job() as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "第一讲.pptx", "第二讲.ppt");
    await wrapper.find("[data-test='sb-file-up-1']").trigger("click"); // 第二讲在前
    const start = wrapper.findAll(".stub-button").find((b) => b.text().includes("开始解析并建库"));
    await start!.trigger("click");
    await flushPromises();
    expect(api.uploadFiles).toHaveBeenCalledTimes(1);
    const sent = vi.mocked(api.uploadFiles).mock.calls[0][0] as File[];
    expect(sent.map((f) => f.name)).toEqual(["第二讲.ppt", "第一讲.pptx"]);
    wrapper.unmount();
  });

  it("v2.1.1（契约7）：每个文件旁有教材/题库二选一，默认教材", async () => {
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "教材.pdf", "习题册.pdf");
    const items = wrapper.findAll(".sb__file-item");
    expect(items.length).toBe(2);
    for (let i = 0; i < 2; i++) {
      const textbook = wrapper.find(`[data-test='sb-file-role-textbook-${i}']`);
      const bank = wrapper.find(`[data-test='sb-file-role-bank-${i}']`);
      expect(textbook.exists()).toBe(true);
      expect(bank.exists()).toBe(true);
      expect((textbook.element as HTMLInputElement).checked).toBe(true);
      expect((bank.element as HTMLInputElement).checked).toBe(false);
    }
    expect(wrapper.text()).toContain("这是教材/PPT");
    expect(wrapper.text()).toContain("这是习题/题库");
    wrapper.unmount();
  });

  it("v2.1.1（契约7）：角色随文件移动/移除保持对齐，并随上传提交", async () => {
    vi.mocked(api.uploadFiles).mockResolvedValue(job() as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "教材.pdf", "习题册.pdf");
    // 第二个文件标为题库。
    await wrapper.find("[data-test='sb-file-role-bank-1']").setValue(true);
    // 上移题库到第一位：角色必须跟着文件走。
    await wrapper.find("[data-test='sb-file-up-1']").trigger("click");
    expect(
      (wrapper.find("[data-test='sb-file-role-bank-0']").element as HTMLInputElement).checked,
    ).toBe(true);
    expect(
      (wrapper.find("[data-test='sb-file-role-textbook-1']").element as HTMLInputElement).checked,
    ).toBe(true);
    const start = wrapper.findAll(".stub-button").find((b) => b.text().includes("开始解析并建库"));
    await start!.trigger("click");
    await flushPromises();
    expect(api.uploadFiles).toHaveBeenCalledTimes(1);
    const call = vi.mocked(api.uploadFiles).mock.calls[0];
    expect((call[0] as File[]).map((f) => f.name)).toEqual(["习题册.pdf", "教材.pdf"]);
    expect(call[3]).toEqual(["bank", "textbook"]);
    wrapper.unmount();
  });

  it("v2.1.1（契约7）：移除文件后角色不错位", async () => {
    vi.mocked(api.uploadFiles).mockResolvedValue(job() as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    await pick(wrapper, "A.pdf", "B.pdf", "C.pdf");
    await wrapper.find("[data-test='sb-file-role-bank-1']").setValue(true); // B 是题库
    await wrapper.find("[data-test='sb-file-remove-0']").trigger("click"); // 移除 A
    // B 现在是第 0 个，仍是题库；C 仍是教材。
    expect(
      (wrapper.find("[data-test='sb-file-role-bank-0']").element as HTMLInputElement).checked,
    ).toBe(true);
    expect(
      (wrapper.find("[data-test='sb-file-role-textbook-1']").element as HTMLInputElement).checked,
    ).toBe(true);
    const start = wrapper.findAll(".stub-button").find((b) => b.text().includes("开始解析并建库"));
    await start!.trigger("click");
    await flushPromises();
    const call = vi.mocked(api.uploadFiles).mock.calls[0];
    expect((call[0] as File[]).map((f) => f.name)).toEqual(["B.pdf", "C.pdf"]);
    expect(call[3]).toEqual(["bank", "textbook"]);
    wrapper.unmount();
  });
});

describe("自建库页：进度与失败重试", () => {
  it("进行中展示阶段文案与进度条", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([job()] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    expect(wrapper.find(".sb__running").exists()).toBe(true);
    expect(wrapper.find(".sb__stage").text()).toContain("正在解析 PDF");
    expect(wrapper.find(".stub-progress").attributes("data-percentage")).toBe("40");
    wrapper.unmount();
  });

  it("多分片时逐片展示状态", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({
        part_count: 2,
        page_count: 450,
        parts: [
          { index: 0, pages: 200, done: true, error: "" },
          { index: 1, pages: 250, done: false, error: "" },
        ],
      }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const parts = wrapper.findAll(".sb__part");
    expect(parts.length).toBe(2);
    expect(parts[0]!.text()).toContain("已完成");
    expect(parts[1]!.text()).toContain("处理中");
    wrapper.unmount();
  });

  it("上游降级排队时明确告知任务不会丢（v1.4）", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({ upstream_degraded: true }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const waiting = wrapper.find(".sb__waiting");
    expect(waiting.exists()).toBe(true);
    expect(waiting.text()).toContain("任务不会丢失");
    expect(waiting.text()).toContain("无需重复上传");
    wrapper.unmount();
  });

  it("本人前面还有任务时显示排队数（v1.4）", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([job({ queue_ahead: 2 })] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    expect(wrapper.find(".sb__waiting").text()).toContain("2 个任务");
    wrapper.unmount();
  });

  it("正常进行中不显示排队提示", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({ queue_ahead: 0, upstream_degraded: false }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    expect(wrapper.find(".sb__waiting").exists()).toBe(false);
    wrapper.unmount();
  });

  it("失败时说明原因并给重试按钮", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({
        status: "failed",
        stage: "parsing",
        error_code: "bad_file",
        error_detail: "这份 PDF 无法解析：文件可能已损坏、被加密。请换一份文件。",
      }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const failed = wrapper.find(".sb__failed");
    expect(failed.exists()).toBe(true);
    expect(failed.text()).toContain("无法解析");
    const retry = failed.findAll(".stub-button").find((b) => b.text().includes("重试解析"));
    expect(retry).toBeDefined();
    wrapper.unmount();
  });

  it("拥堵类失败额外提示耐心等待", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({
        status: "failed",
        error_code: "congested",
        error_detail: "解析服务当前排队较多，正在等待处理。请耐心等待。",
      }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    expect(wrapper.find(".sb__failed").text()).toContain("不是你的文件有问题");
    wrapper.unmount();
  });

  it("点重试真的调用接口并说明不重复计费", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({ status: "failed", error_code: "congested", error_detail: "排队中" }),
    ] as never);
    vi.mocked(api.retryJob).mockResolvedValue(job({ status: "pending", retry_count: 1 }) as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const retry = wrapper
      .find(".sb__failed")
      .findAll(".stub-button")
      .find((b) => b.text().includes("重试解析"));
    await retry!.trigger("click");
    await flushPromises();
    expect(api.retryJob).toHaveBeenCalledWith("j1");
    expect(wrapper.text()).toContain("不会重复计费");
    wrapper.unmount();
  });

  it("成功后可打开我的知识库（用后端回传的 slug）", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({
        status: "success",
        stage: "done",
        progress: 100,
        space_id: "sp1",
        space_slug: "my-abc123",
        charged_pages: 120,
        report: { files: 18, images_kept: 6, images_dropped: 9 },
      }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const done = wrapper.find(".sb__done");
    expect(done.text()).toContain("18 篇笔记");
    expect(done.text()).toContain("保留图片 6 张");
    const open = done.findAll(".stub-button").find((b) => b.text().includes("打开我的知识库"));
    await open!.trigger("click");
    expect(push).toHaveBeenCalledWith({ name: "space", params: { slug: "my-abc123" } });
    wrapper.unmount();
  });

  it("功能关闭时给出明确提示且不能提交", async () => {
    vi.mocked(api.fetchQuota).mockResolvedValue({ ...QUOTA, enabled: false } as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    expect(wrapper.text()).toContain("当前未开放");
    wrapper.unmount();
  });

  it("v2.0.1：停滞提示诚实报告并指向取消/重试，不再承诺绝对 150 分钟", async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(api.fetchJobs).mockResolvedValue([job()] as never);
      vi.mocked(api.fetchJob).mockResolvedValue(job() as never);
      const wrapper = mount(SelfBuildView);
      await flushPromises();
      // 第一次轮询记下进度签名（重置停滞计时）。
      await vi.advanceTimersByTimeAsync(2000);
      // 之后进度一直不变：5 分钟后出现停滞提示。
      await vi.advanceTimersByTimeAsync(5 * 60000 + 2000);
      const waiting = wrapper.findAll(".sb__waiting").map((w) => w.text()).join("\n");
      expect(waiting).toContain("没有新进展");
      expect(waiting).toContain("取消任务");
      expect(waiting).not.toContain("150 分钟");
      // 真停滞时取消入口就在同一区块，用户不必干等。
      expect(wrapper.find('[data-test="sb-cancel"]').exists()).toBe(true);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("v2.0.1：解析中显示页/批细进度与按页百分比，不冻结在 6%", async () => {
    vi.mocked(api.fetchJobs).mockResolvedValue([
      job({
        progress: 25,
        progress_detail: {
          stage: "parsing",
          stage_label: "解析",
          pages_done: 30,
          pages_total: 120,
          batches_done: 7,
          batches_total: 30,
          current_batch: 8,
          retries: 2,
          last_error: "",
          model: "qwen3.8-flash",
          last_progress_at: new Date().toISOString(),
        },
      }),
    ] as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const line = wrapper.find('[data-test="sb-progress-detail"]');
    expect(line.exists()).toBe(true);
    expect(line.text()).toContain("30/120 页");
    expect(line.text()).toContain("25%");
    expect(line.text()).toContain("第 8/30 批");
    expect(line.text()).toContain("重试 2 次");
    // 两条进度：粗条（后端 progress）＋按页细条。
    const bars = wrapper.findAll(".stub-progress");
    expect(bars.length).toBe(2);
    expect(bars[1]!.attributes("data-percentage")).toBe("25");
    wrapper.unmount();
  });

  it("v2.0.1：后端心跳新鲜时不误报停滞；心跳陈旧时如实累计", async () => {
    vi.useFakeTimers();
    try {
      const fresh = job({
        progress_detail: {
          pages_done: 10,
          pages_total: 120,
          last_progress_at: new Date().toISOString(),
        },
      });
      vi.mocked(api.fetchJobs).mockResolvedValue([fresh] as never);
      vi.mocked(api.fetchJob).mockResolvedValue(fresh as never);
      const wrapper = mount(SelfBuildView);
      await flushPromises();
      await vi.advanceTimersByTimeAsync(2000);
      // 粗进度 6 分钟没动，但心跳一直新鲜（模拟慢批在途续心跳）→ 不报停滞。
      for (let i = 0; i < 3; i++) {
        await vi.advanceTimersByTimeAsync(2 * 60000);
        const beating = job({
          progress_detail: {
            pages_done: 10,
            pages_total: 120,
            last_progress_at: new Date().toISOString(),
          },
        });
        vi.mocked(api.fetchJob).mockResolvedValue(beating as never);
        await vi.advanceTimersByTimeAsync(2000);
      }
      expect(wrapper.find('[data-test="sb-stall-hint"]').exists()).toBe(false);
      wrapper.unmount();

      // 心跳停在 10 分钟前 → 如实报「10 分钟没有新进展」。
      const stale = job({
        progress_detail: {
          pages_done: 10,
          pages_total: 120,
          last_progress_at: new Date(Date.now() - 10 * 60000).toISOString(),
        },
      });
      vi.mocked(api.fetchJobs).mockResolvedValue([stale] as never);
      vi.mocked(api.fetchJob).mockResolvedValue(stale as never);
      const w2 = mount(SelfBuildView);
      await flushPromises();
      const hint = w2.find('[data-test="sb-stall-hint"]');
      expect(hint.exists()).toBe(true);
      expect(hint.text()).toContain("10 分钟没有新进展");
      w2.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("v1.2.4 J：额度区展示当前解析模式（全视觉）", async () => {
    vi.mocked(api.fetchQuota).mockResolvedValue({
      ...QUOTA,
      parse_engine: "vision",
    } as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    const badge = wrapper.find("[data-test='sb-engine']");
    expect(badge.exists()).toBe(true);
    expect(badge.text()).toContain("全视觉模型");
    // v2.0.5：删去「当前解析模式」说明文字，仅保留模式名。
    expect(badge.text()).not.toContain("当前解析模式");
    wrapper.unmount();
  });

  it("v1.2.4 J：MinerU＋视觉模式如实标注，旧后端无字段则不显示", async () => {
    vi.mocked(api.fetchQuota).mockResolvedValue({
      ...QUOTA,
      parse_engine: "mineru_vision",
    } as never);
    const wrapper = mount(SelfBuildView);
    await flushPromises();
    expect(wrapper.find("[data-test='sb-engine']").text()).toContain("MinerU");
    wrapper.unmount();

    // 旧后端：额度响应没有 parse_engine 字段 → 不显示徽标。
    vi.mocked(api.fetchQuota).mockResolvedValue(QUOTA as never);
    const legacy = mount(SelfBuildView);
    await flushPromises();
    expect(legacy.find("[data-test='sb-engine']").exists()).toBe(false);
    legacy.unmount();
  });
});
