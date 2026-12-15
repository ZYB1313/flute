/**
 * 自建库控制台（v1.3）的接线与泄漏测试。
 *
 * 两条最值得测的
 * --------------
 * 1. **不显示假余额**：MinerU 免费内测，没有货币余额。页面必须显示今日额度与到期，
 *    而不是编一个「余额」数字让运营据此决策。
 * 2. **同账号共享额度**：站主三把 token 属同一账号，拥堵按组汇总；把三把余量相加
 *    会把容量高估三倍。这里断言渲染的是后端给的组数据，不是前端自己求和。
 *
 * 外加泄漏门禁：令牌明文/密文不得出现在 DOM 任何位置。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/adminSelfBuild", () => ({
  listMineruTokens: vi.fn(),
  createMineruToken: vi.fn(),
  updateMineruToken: vi.fn(),
  deleteMineruToken: vi.fn(),
  listSelfBuildJobs: vi.fn(),
  cancelSelfBuildJob: vi.fn(),
  listSelfBuildQuotas: vi.fn(),
  patchSelfBuildQuota: vi.fn(),
  signSelfBuildFile: vi.fn(),
  probeMineruTokens: vi.fn(),
  listMineruTokenProbes: vi.fn(),
}));

// v1.2.4：控制台新增「解析引擎与 AI 模型」卡片，挂载时并行拉后台配置。
// 不模拟的话 refresh() 的 Promise.all 会因真实 HTTP 失败而整页报错。
vi.mock("@/api/adminApi", () => ({
  getAllConfig: vi.fn(),
  putConfig: vi.fn(),
}));

// v2.0.5：池区块新增连通性检测；不模拟会真实发 HTTP。
vi.mock("@/api/adminConsole", () => ({
  probeSelfBuild: vi.fn(),
  listSelfBuildProbes: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "quaternary", "disabled"],
    emits: ["click"],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "showPasswordOn"],
    emits: ["update:value"],
    template:
      '<input class="stub-input" :type="type" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NInputNumber: {
    name: "NInputNumber",
    props: ["value", "min", "max", "size"],
    emits: ["update:value"],
    template:
      '<input class="stub-number" type="number" :value="value" @input="$emit(\'update:value\', Number($event.target.value))" />',
  },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "size"],
    emits: ["update:value"],
    template:
      '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NSwitch: {
    name: "NSwitch",
    props: ["value", "size"],
    emits: ["update:value"],
    template:
      '<button class="stub-switch" @click="$emit(\'update:value\', !value)">{{ value ? "on" : "off" }}</button>',
  },
  NTag: {
    name: "NTag",
    props: ["type", "size"],
    template: '<span class="stub-tag" :data-type="type"><slot /></span>',
  },
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }),
}));

import AdminSelfBuildView from "@/views/admin/AdminSelfBuildView.vue";
import * as api from "@/api/adminSelfBuild";
import * as adminApi from "@/api/adminApi";
import * as consoleApi from "@/api/adminConsole";

const SECRET = "sk-super-secret-mineru-token";

function tokenRow(overrides: Record<string, unknown> = {}) {
  return {
    id: "t1",
    name: "mineru-1",
    configured: "已配置",
    account_group: "acct-1",
    daily_priority_pages: 2000,
    day_pages: 600,
    day_key: "2026-11-23",
    headroom: 1400,
    enabled: true,
    expires_at: "2026-12-31T00:00:00+00:00",
    expired: false,
    expires_soon: false,
    success_count: 10,
    fail_count: 1,
    fail_rate: 9.1,
    cooldown_until: null,
    cooling: false,
    last_error: "",
    last_used_at: null,
    configured_flag: true,
    ...overrides,
  };
}

const SUMMARY = {
  jobs: [
    {
      id: "j1",
      user_email: "reader@example.com",
      title: "高等数学",
      filename: "第一讲.pptx 等 2 个文件",
      files: [
        { index: 0, filename: "第一讲.pptx", pages: 20, done: true },
        { index: 1, filename: "第二讲.ppt", pages: 30, done: false },
      ],
      page_count: 450,
      part_count: 3,
      stage: "parsing",
      progress: 40,
      status: "running",
      error_code: "",
      error_detail: "",
      retry_count: 0,
      charged_pages: 200,
      tokens_used: 120000,
      created_at: null,
      started_at: "2026-12-11T00:00:00+00:00",
      finished_at: null,
      duration_seconds: 125,
    },
  ],
  counters: { running: 1, failed: 2 },
  total_pages: 1200,
  total_tokens: 900000,
  estimated_cost_cny: 2.43,
  cost_is_estimate: true,
  price_note: "按 qwen3.8-flash 公开单价估算；实际账单以阿里云控制台为准。",
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(adminApi.getAllConfig).mockResolvedValue({
    items: [
      { key: "selfbuild_parse_engine", value: "vision" },
      { key: "selfbuild_model", value: "qwen3.8-flash" },
      { key: "selfbuild_base_url", value: "" },
      { key: "selfbuild_api_key", value: "***set***" },
      { key: "selfbuild_image_vision_enabled", value: true },
      { key: "selfbuild_split_pages", value: 200 },
      { key: "selfbuild_model_pool", value: [] },
      { key: "selfbuild_max_concurrency", value: 1 },
      { key: "selfbuild_quality_mode", value: "lenient" },
    ],
  } as never);
  vi.mocked(adminApi.putConfig).mockResolvedValue({ ok: true } as never);
  vi.mocked(api.listMineruTokens).mockResolvedValue({
    tokens: [tokenRow()],
    groups: [
      { group: "acct-1", budget: 2000, used: 1800, tokens: 3, headroom: 200, congested: false },
    ],
  } as never);
  vi.mocked(api.listSelfBuildJobs).mockResolvedValue(SUMMARY as never);
  vi.mocked(api.listSelfBuildQuotas).mockResolvedValue([
    {
      user_id: "u1",
      user_email: "reader@example.com",
      lifetime_pages: 1500,
      bonus_pages: 0,
      used_pages: 300,
      remaining_pages: 1200,
      month_pages: 300,
      month_key: "2026-11-01",
    },
  ] as never);
  vi.mocked(consoleApi.listSelfBuildProbes).mockResolvedValue({ items: [] } as never);
  vi.mocked(api.listMineruTokenProbes).mockResolvedValue({ items: [] } as never);
});

describe("V2.0.5：自建库连通性检测", () => {
  it("池区块有检测按钮；点击后调探测接口并渲染逐条结果", async () => {
    vi.mocked(consoleApi.probeSelfBuild).mockResolvedValue({
      items: [
        {
          target: "main",
          model: "qwen3.8-flash",
          label: "主通道",
          ok: false,
          reachable: true,
          latency_ms: 80,
          error_kind: "rate_limited",
          message: "上游限流，稍后重试",
          checked_at: "2026-12-14T12:00:00+00:00",
          status: 429,
        },
        {
          target: "pool:0",
          model: "glm-4-flash",
          label: "千问A",
          ok: true,
          reachable: true,
          latency_ms: 120,
          error_kind: "ok",
          message: "通道连通",
          checked_at: "2026-12-14T12:00:00+00:00",
          status: 200,
        },
      ],
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();

    const btn = wrapper.find("[data-test='selfbuild-probe']");
    expect(btn.exists()).toBe(true);
    await btn.trigger("click");
    await flushPromises();
    expect(consoleApi.probeSelfBuild).toHaveBeenCalledTimes(1);

    const rows = wrapper.findAll("[data-test='selfbuild-probe-row']");
    expect(rows.length).toBe(2);
    expect(rows[0].text()).toContain("可达但异常");
    expect(rows[0].text()).toContain("上游限流");
    expect(rows[1].text()).toContain("连通");
    expect(rows[1].text()).toContain("千问A");
    wrapper.unmount();
  });

  it("进页读缓存渲染结果；探测失败如实报错不崩页", async () => {
    vi.mocked(consoleApi.listSelfBuildProbes).mockResolvedValue({
      items: [
        {
          target: "main",
          model: "qwen3.8-flash",
          label: "主通道",
          ok: true,
          reachable: true,
          latency_ms: 90,
          error_kind: "ok",
          message: "通道连通",
          checked_at: "2026-12-14T12:00:00+00:00",
          status: 200,
        },
      ],
    } as never);
    vi.mocked(consoleApi.probeSelfBuild).mockRejectedValue(new Error("网络异常"));
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    expect(wrapper.findAll("[data-test='selfbuild-probe-row']").length).toBe(1);

    await wrapper.find("[data-test='selfbuild-probe']").trigger("click");
    await flushPromises();
    // 失败不清空既有结果、不整页报错。
    expect(wrapper.findAll("[data-test='selfbuild-probe-row']").length).toBe(1);
    expect(wrapper.find(".asb__pool").exists()).toBe(true);
    wrapper.unmount();
  });
});

describe("V2.0.6：MinerU 令牌健康检测（需求⑩）", () => {
  it("令牌区有检测健康按钮；点击后调探测接口、渲染逐条结果并刷新令牌表", async () => {
    const probeItems = [
      {
        token_id: "t1",
        name: "mineru-1",
        ok: true,
        reachable: true,
        latency_ms: 120,
        error_kind: "ok",
        message: "令牌有效",
        checked_at: "2026-12-14T12:00:00+00:00",
        status: 200,
      },
      {
        token_id: "t2",
        name: "mineru-2",
        ok: false,
        reachable: true,
        latency_ms: 80,
        error_kind: "rate_limited",
        message: "上游限流，稍后重试",
        checked_at: "2026-12-14T12:00:00+00:00",
        status: 429,
      },
    ];
    vi.mocked(api.probeMineruTokens).mockResolvedValue({ items: probeItems } as never);
    // 探测成功后 refresh() 会回读缓存：后端探测即写缓存，替身保持一致。
    vi.mocked(api.listMineruTokenProbes).mockResolvedValue({ items: probeItems } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();

    const btn = wrapper.find("[data-test='mineru-probe']");
    expect(btn.exists()).toBe(true);
    await btn.trigger("click");
    await flushPromises();
    expect(api.probeMineruTokens).toHaveBeenCalledTimes(1);

    const rows = wrapper.findAll("[data-test='mineru-probe-row']");
    expect(rows.length).toBe(2);
    expect(rows[0].text()).toContain("健康");
    expect(rows[0].text()).toContain("mineru-1");
    expect(rows[1].text()).toContain("可达但异常");
    expect(rows[1].text()).toContain("上游限流");
    // 探通即解除冷却：探测后 refresh() 会再读一次令牌探测缓存（挂载 1 + 探测后 1）。
    expect(api.listMineruTokenProbes).toHaveBeenCalledTimes(2);
    // 泄漏门禁：探测结果区不出现令牌明文/密文。
    expect(wrapper.text()).not.toContain(SECRET);
    wrapper.unmount();
  });

  it("进页读缓存渲染令牌探测结果；探测失败如实报错不清空不崩页", async () => {
    vi.mocked(api.listMineruTokenProbes).mockResolvedValue({
      items: [
        {
          token_id: "t1",
          name: "mineru-1",
          ok: true,
          reachable: true,
          latency_ms: 90,
          error_kind: "ok",
          message: "令牌有效",
          checked_at: "2026-12-14T12:00:00+00:00",
          status: 200,
        },
      ],
    } as never);
    vi.mocked(api.probeMineruTokens).mockRejectedValue(new Error("网络异常"));
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    expect(wrapper.findAll("[data-test='mineru-probe-row']").length).toBe(1);

    await wrapper.find("[data-test='mineru-probe']").trigger("click");
    await flushPromises();
    // 失败不清空既有结果、不整页报错。
    expect(wrapper.findAll("[data-test='mineru-probe-row']").length).toBe(1);
    expect(wrapper.find("[data-test='token-add-form']").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("自建库控制台", () => {
  it("展示按账号共享的今日额度，不把多令牌余量相加", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const groups = wrapper.findAll(".asb__group");
    expect(groups.length).toBe(1);
    // 后端给的组余量是 200（2000-1800），不是 3×1400。
    expect(groups[0]!.text()).toContain("1800 / 2000");
    expect(groups[0]!.text()).toContain("余 200");
    expect(groups[0]!.text()).toContain("3 个令牌");
    // 「共享」是区块级说明（同账号多令牌共用一份额度），不在每一行里重复。
    expect(wrapper.text()).toContain("共享");
    wrapper.unmount();
  });

  it("额度用满时标注降级排队而不是失败", async () => {
    vi.mocked(api.listMineruTokens).mockResolvedValue({
      tokens: [tokenRow()],
      groups: [
        { group: "acct-1", budget: 2000, used: 2400, tokens: 3, headroom: 0, congested: true },
      ],
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    expect(wrapper.find(".asb__group").text()).toContain("降级排队");
    wrapper.unmount();
  });

  it("不显示货币余额，只显示今日额度与到期", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const text = wrapper.text();
    expect(text).not.toContain("MinerU 余额");
    expect(text).toContain("今日解析额度");
    expect(text).toContain("到期");
    wrapper.unmount();
  });

  it("令牌即将到期与已过期分别预警", async () => {
    vi.mocked(api.listMineruTokens).mockResolvedValue({
      tokens: [
        tokenRow({ id: "a", name: "soon", expires_soon: true }),
        tokenRow({ id: "b", name: "dead", expired: true }),
      ],
      groups: [],
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const tags = wrapper.findAll(".stub-tag").map((t) => t.text());
    expect(tags).toContain("即将到期");
    expect(tags).toContain("已过期");
    wrapper.unmount();
  });

  it("费用明确标注为估算并给出依据", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("估算费用");
    expect(text).toContain("实际账单以阿里云控制台为准");
    wrapper.unmount();
  });

  it("令牌明文与密文都不出现在页面上", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    expect(wrapper.html()).not.toContain(SECRET);
    expect(wrapper.text()).toContain("已配置");
    wrapper.unmount();
  });

  it("新增表单的令牌输入是密码框，提交后清空", async () => {
    vi.mocked(api.createMineruToken).mockResolvedValue(tokenRow() as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const addBtn = wrapper
      .findAll(".stub-button")
      .find((b) => b.text().includes("新增令牌"));
    await addBtn!.trigger("click");
    await flushPromises();

    // v1.2.4：页面上方新增了 AI 配置卡片（也含输入框与密码框），必须把选择器
    // 限定在「新增令牌」表单内，否则会选错元素。
    const form = wrapper.find("[data-test='token-add-form']");
    const inputs = form.findAll(".stub-input");
    const secretInput = inputs.find((i) => i.attributes("type") === "password");
    expect(secretInput).toBeDefined();

    const nameInput = inputs[0]!;
    await nameInput.setValue("mineru-2");
    await secretInput!.setValue(SECRET);
    const save = form.findAll(".stub-button").find((b) => b.text() === "保存");
    await save!.trigger("click");
    await flushPromises();

    expect(api.createMineruToken).toHaveBeenCalled();
    const payload = vi.mocked(api.createMineruToken).mock.calls[0]![0];
    expect(payload.token).toBe(SECRET);
    // 提交后表单关闭，凭据不留在 DOM。
    expect(wrapper.html()).not.toContain(SECRET);
    wrapper.unmount();
  });

  it("展示任务监控与用户额度", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("reader@example.com");
    expect(text).toContain("高等数学");
    expect(text).toContain("450 / 3");
    expect(text).toContain("1500");
    expect(text).toContain("终身授予额不可改");
    wrapper.unmount();
  });

  it("v2.0.1：任务行显示中文阶段＋页/批细进度＋最近活动＋重试/错误", async () => {
    const detailed = {
      ...SUMMARY,
      jobs: [
        {
          ...SUMMARY.jobs[0],
          progress_detail: {
            stage: "parsing",
            stage_label: "解析",
            pages_done: 180,
            pages_total: 450,
            batches_done: 45,
            batches_total: 113,
            current_batch: 46,
            retries: 3,
            last_error: "rate_limited",
            model: "qwen3.8-flash",
            last_progress_at: new Date(Date.now() - 90 * 1000).toISOString(),
          },
        },
      ],
    };
    vi.mocked(api.listSelfBuildJobs).mockResolvedValue(detailed as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const cell = wrapper.find('[data-test="job-stage-j1"]');
    expect(cell.exists()).toBe(true);
    expect(cell.text()).toContain("解析（40%）");
    expect(cell.text()).toContain("页 180/450");
    expect(cell.text()).toContain("批 45/113");
    expect(cell.text()).toContain("当前第 46 批");
    expect(cell.text()).toContain("最近活动 1分钟前");
    expect(cell.text()).toContain("qwen3.8-flash");
    expect(cell.text()).toContain("重试 3 次");
    expect(cell.text()).toContain("最近错误 rate_limited");
    wrapper.unmount();
  });

  it("v2.0.1：旧任务无细进度时回退中文粗阶段，不报错", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const cell = wrapper.find('[data-test="job-stage-j1"]');
    expect(cell.text()).toContain("解析（40%）");
    expect(cell.text()).not.toContain("页 ");
    wrapper.unmount();
  });

  it("调整赠额调用接口", async () => {
    vi.mocked(api.patchSelfBuildQuota).mockResolvedValue({
      user_id: "u1",
      remaining_pages: 1500,
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const edit = wrapper
      .findAll(".stub-button")
      .find((b) => b.text().includes("调整赠额"));
    await edit!.trigger("click");
    await flushPromises();
    const save = wrapper.findAll(".stub-button").find((b) => b.text() === "保存");
    await save!.trigger("click");
    await flushPromises();
    expect(api.patchSelfBuildQuota).toHaveBeenCalledWith("u1", 0);
    wrapper.unmount();
  });

  it("1.2.1 任务A：任务行展示上传文件清单与下载按钮", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("第一讲.pptx");
    expect(text).toContain("第二讲.ppt");
    expect(wrapper.find("[data-test='asb-file-dl-j1-0']").exists()).toBe(true);
    expect(wrapper.find("[data-test='asb-file-dl-j1-1']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("1.2.1 任务A：点下载先签名再触发浏览器下载", async () => {
    vi.mocked(api.signSelfBuildFile).mockResolvedValue({
      url: "/api/v1/admin/self-build/jobs/j1/files/0/download?e=1&u=x&n=y&s=z",
      expires_at: 1,
      filename: "第一讲.pptx",
    } as never);
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    await wrapper.find("[data-test='asb-file-dl-j1-0']").trigger("click");
    await flushPromises();
    expect(api.signSelfBuildFile).toHaveBeenCalledWith("j1", 0);
    expect(clickSpy).toHaveBeenCalled();
    clickSpy.mockRestore();
    wrapper.unmount();
  });
});

describe("自建库控制台：模型池与并发（v1.2.4 J）", () => {
  function seedPoolConfig() {
    vi.mocked(adminApi.getAllConfig).mockResolvedValue({
      items: [
        { key: "selfbuild_parse_engine", value: "vision" },
        { key: "selfbuild_model", value: "qwen3.8-flash" },
        { key: "selfbuild_base_url", value: "" },
        { key: "selfbuild_api_key", value: "***set***" },
        { key: "selfbuild_image_vision_enabled", value: true },
        { key: "selfbuild_split_pages", value: 200 },
        {
          key: "selfbuild_model_pool",
          value: [
            { model: "qwen3.8-flash", weight: 2, label: "千问A", api_key: "***set***" },
            { model: "qwen-vl-max", weight: 1, label: "千问B" },
          ],
        },
        { key: "selfbuild_max_concurrency", value: 3 },
        { key: "selfbuild_quality_mode", value: "lenient" },
      ],
    } as never);
  }

  it("模型池行与并发上限按后台配置上屏", async () => {
    seedPoolConfig();
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const rows = wrapper.findAll("[data-test='pool-row']");
    expect(rows.length).toBe(2);
    const inputByPlaceholder = (row: (typeof rows)[number], ph: string) =>
      row.findAll(".stub-input").find((i) => i.attributes("placeholder")?.includes(ph))!
        .element as HTMLInputElement;
    expect(rows.map((r) => inputByPlaceholder(r, "模型名称").value)).toEqual([
      "qwen3.8-flash",
      "qwen-vl-max",
    ]);
    expect(rows.map((r) => inputByPlaceholder(r, "条目名称").value)).toEqual(["千问A", "千问B"]);
    // 已配置的条目 Key 只回显掩码，输入框必须是密码框。
    const keyA = rows[0]!
      .findAll(".stub-input")
      .find((i) => i.attributes("placeholder")?.includes("API Key"))!;
    expect((keyA.element as HTMLInputElement).value).toBe("***set***");
    expect(keyA.attributes("type")).toBe("password");
    const weightInputs = rows.map((r) => r.find(".stub-number").element as HTMLInputElement);
    expect(weightInputs.map((i) => Number(i.value))).toEqual([2, 1]);
    const conc = wrapper.find("[data-test='sb-concurrency'] .stub-number");
    expect(Number((conc.element as HTMLInputElement).value)).toBe(3);
    wrapper.unmount();
  });

  it("保存提交模型池与并发上限（过滤空行、权重兜底）", async () => {
    seedPoolConfig();
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    // 追加一行只填模型名（权重留默认），再追加一个全空行（应被过滤）。
    const add = wrapper.find("[data-test='pool-add']");
    await add.trigger("click");
    await flushPromises();
    let rows = wrapper.findAll("[data-test='pool-row']");
    await rows[2]!
      .findAll(".stub-input")
      .find((i) => i.attributes("placeholder")?.includes("模型名称"))!
      .setValue("qwen-plus");
    await add.trigger("click");
    await flushPromises();
    const save = wrapper
      .findAll(".stub-button")
      .find((b) => b.text() === "保存配置");
    await save!.trigger("click");
    await flushPromises();
    expect(adminApi.putConfig).toHaveBeenCalled();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0] as Record<string, unknown>;
    expect(payload.selfbuild_model_pool).toEqual([
      { model: "qwen3.8-flash", weight: 2, label: "千问A", api_key: "***set***" },
      { model: "qwen-vl-max", weight: 1, label: "千问B" },
      { model: "qwen-plus", weight: 1 },
    ]);
    expect(payload.selfbuild_max_concurrency).toBe(3);
    // 原有 6 键仍随同提交（掩码原样回传＝不变）。
    expect(payload.selfbuild_api_key).toBe("***set***");
    wrapper.unmount();
  });

  it("一键切到 MinerU＋视觉：立即提交并回读确认", async () => {
    seedPoolConfig();
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const btn = wrapper.find("[data-test='engine-switch-mineru_vision']");
    expect(btn.exists()).toBe(true);
    // 保存成功后 refresh() 会回读配置：模拟服务器已持久化新引擎。
    vi.mocked(adminApi.getAllConfig).mockResolvedValue({
      items: [
        { key: "selfbuild_parse_engine", value: "mineru_vision" },
        { key: "selfbuild_model", value: "qwen3.8-flash" },
        { key: "selfbuild_base_url", value: "" },
        { key: "selfbuild_api_key", value: "***set***" },
        { key: "selfbuild_image_vision_enabled", value: true },
        { key: "selfbuild_split_pages", value: 200 },
        { key: "selfbuild_model_pool", value: [] },
        { key: "selfbuild_max_concurrency", value: 3 },
      ],
    } as never);
    await btn.trigger("click");
    await flushPromises();
    expect(adminApi.putConfig).toHaveBeenCalled();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0] as Record<string, unknown>;
    expect(payload.selfbuild_parse_engine).toBe("mineru_vision");
    // 回读后下拉同步为新引擎。
    const select = wrapper.find(".asb__field--wide .stub-select");
    expect((select.element as HTMLSelectElement).value).toBe("mineru_vision");
    wrapper.unmount();
  });

  it("一键切到全视觉：立即提交 vision", async () => {
    vi.mocked(adminApi.getAllConfig).mockResolvedValue({
      items: [
        { key: "selfbuild_parse_engine", value: "mineru_vision" },
        { key: "selfbuild_model", value: "qwen3.8-flash" },
        { key: "selfbuild_base_url", value: "" },
        { key: "selfbuild_api_key", value: "***set***" },
        { key: "selfbuild_image_vision_enabled", value: true },
        { key: "selfbuild_split_pages", value: 200 },
        { key: "selfbuild_model_pool", value: [] },
        { key: "selfbuild_max_concurrency", value: 1 },
      ],
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    await wrapper.find("[data-test='engine-switch-vision']").trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0] as Record<string, unknown>;
    expect(payload.selfbuild_parse_engine).toBe("vision");
    wrapper.unmount();
  });
});

describe("自建库控制台：逐条 Key 与任务耗时/取消（v1.2.5）", () => {
  it("新池行可录入名称与独立 Key，保存载荷携带明文新 Key", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    await wrapper.find("[data-test='pool-add']").trigger("click");
    await flushPromises();
    const row = wrapper.findAll("[data-test='pool-row']")[0]!;
    const byPh = (ph: string) =>
      row.findAll(".stub-input").find((i) => i.attributes("placeholder")?.includes(ph))!;
    await byPh("模型名称").setValue("qwen3.8-flash");
    await byPh("条目名称").setValue("千问A");
    await byPh("API Key").setValue("sk-new-key-1");
    const save = wrapper.findAll(".stub-button").find((b) => b.text() === "保存配置");
    await save!.trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0] as Record<string, unknown>;
    expect(payload.selfbuild_model_pool).toEqual([
      { model: "qwen3.8-flash", weight: 1, label: "千问A", api_key: "sk-new-key-1" },
    ]);
    wrapper.unmount();
  });

  it("任务表显示耗时，进行中任务可取消并刷新", async () => {
    vi.mocked(api.cancelSelfBuildJob).mockResolvedValue({
      id: "j1",
      status: "cancelled",
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    expect(wrapper.text()).toContain("耗时");
    expect(wrapper.text()).toContain("2分5秒");
    const btn = wrapper.find("[data-test='job-cancel-j1']");
    expect(btn.exists()).toBe(true);
    await btn.trigger("click");
    await flushPromises();
    expect(api.cancelSelfBuildJob).toHaveBeenCalledWith("j1");
    // 取消后刷新任务列表（首次挂载 + 取消后各一次）。
    expect(api.listSelfBuildJobs).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("终态任务不显示取消按钮，耗时为空显示占位", async () => {
    vi.mocked(api.listSelfBuildJobs).mockResolvedValue({
      ...SUMMARY,
      jobs: [
        {
          ...SUMMARY.jobs[0]!,
          status: "success",
          duration_seconds: null,
          finished_at: "2026-12-11T00:02:00+00:00",
        },
      ],
    } as never);
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    expect(wrapper.find("[data-test='job-cancel-j1']").exists()).toBe(false);
    expect(wrapper.text()).toContain("—");
    wrapper.unmount();
  });
});

describe("自建库控制台：建库质量校验档位（v1.2.4）", () => {
  it("质量校验档位按后台配置上屏，缺省为宽松", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const select = wrapper.find("[data-test='sb-quality-mode'] .stub-select");
    expect((select.element as HTMLSelectElement).value).toBe("lenient");
    wrapper.unmount();
  });

  it("改为关闭后保存，载荷携带质量档位", async () => {
    const wrapper = mount(AdminSelfBuildView);
    await flushPromises();
    const select = wrapper.find("[data-test='sb-quality-mode'] .stub-select");
    await select.setValue("off");
    const save = wrapper
      .findAll(".stub-button")
      .find((b) => b.text() === "保存配置");
    await save!.trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0] as Record<string, unknown>;
    expect(payload.selfbuild_quality_mode).toBe("off");
    wrapper.unmount();
  });
});
