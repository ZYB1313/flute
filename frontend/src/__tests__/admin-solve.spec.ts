/**
 * 大题陪写控制台的接线测试。
 *
 * 最值得测的
 * ----------
 * 1. **加载渲染分组**：挂载并行拉 /admin/config 与通道列表，两个分组卡片
 *    （陪写 AI / 模型池）都要在，通道下拉 label 带名称+模型+档位。
 *    v2.1.1（契约9）：APK 镜像整块挪到站点配置页，本页不得再渲染或提交 apk_*。
 * 2. **保存 payload 键正确**：PUT /admin/config 批量写，键必须是后端白名单的
 *    solve_* 子集；任何 apk_* 键绝不回提交。
 * 3. **v2.0.4 模型池行表单**：不用 JSON——添加/移除行、深度思考开关、并发钳 1–8、
 *    掩码 Key 原样回传＝保留旧 Key；繁忙度只读展示（不渲染地址与 Key）。
 *
 * 与 admin-self-build.spec 同纪律：naive-ui 全 stub、api 全 mock，不打真实 HTTP。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

const msg = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }));

vi.mock("@/api/adminApi", () => ({
  getAllConfig: vi.fn(),
  putConfig: vi.fn(),
}));

vi.mock("@/api/adminConsole", () => ({
  listChannels: vi.fn(),
  getSolveInkStatus: vi.fn().mockResolvedValue({ switched_on: true, has_credentials: false }),
  getSolvePoolStatus: vi.fn(),
  probeSolvePool: vi.fn(),
  listSolvePoolProbes: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "loading", "disabled", "quaternary"],
    emits: ["click"],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "type", "placeholder", "autosize", "showPasswordOn"],
    emits: ["update:value"],
    template:
      '<textarea v-if="type === \'textarea\'" class="stub-input" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />' +
      '<input v-else class="stub-input" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  NInputNumber: {
    name: "NInputNumber",
    props: ["value", "min", "max"],
    emits: ["update:value"],
    template:
      '<input class="stub-number" type="number" :value="value" :min="min" :max="max" @input="$emit(\'update:value\', Number($event.target.value))" />',
  },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "clearable", "placeholder"],
    emits: ["update:value"],
    template:
      '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NSwitch: {
    name: "NSwitch",
    props: ["value"],
    emits: ["update:value"],
    template:
      '<button class="stub-switch" @click="$emit(\'update:value\', !value)">{{ value ? "on" : "off" }}</button>',
  },
  NTag: {
    name: "NTag",
    props: ["type", "size"],
    template: '<span class="stub-tag" :data-type="type"><slot /></span>',
  },
  useMessage: () => msg,
}));

import * as adminApi from "@/api/adminApi";
import * as consoleApi from "@/api/adminConsole";
import AdminSolveView from "@/views/admin/AdminSolveView.vue";

function channelRow(overrides: Record<string, unknown> = {}) {
  return {
    id: "ch-1",
    name: "千问A",
    provider: "dashscope",
    model: "qwen3.8-flash",
    key_mask: "sk-****abcd",
    key_configured: true,
    weight: 1,
    tier: "free",
    upstream_max_concurrency: 2,
    upstream_max_rpm: 60,
    upstream_max_tpm: 100000,
    health_score: 1,
    cooldown_until: null,
    success_count: 10,
    fail_count: 0,
    enabled: true,
    auto_disabled_reason: null,
    created_at: null,
    ...overrides,
  };
}

const CONFIG_ITEMS = [
  { key: "solve_ai_channel_id", value: "ch-1" },
  { key: "solve_model_pool", value: [{ model: "qwen3.8-flash", weight: 2 }] },
  { key: "solve_gen_timeout_seconds", value: 120 },
  { key: "solve_hint_timeout_seconds", value: 45 },
  { key: "solve_feedback_enabled", value: true },
  { key: "solve_system_prompt", value: "你是陪写老师" },
  { key: "solve_practice_price_credits", value: 120 },
  { key: "solve_correction_price_credits", value: 100 },
  { key: "apk_mirror_enabled", value: true },
  { key: "apk_github_repo", value: "owner/repo" },
  { key: "apk_current_version", value: "1.2.3" },
];

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(adminApi.getAllConfig).mockResolvedValue({ items: CONFIG_ITEMS } as never);
  vi.mocked(consoleApi.listChannels).mockResolvedValue({ items: [channelRow()] } as never);
  vi.mocked(adminApi.putConfig).mockResolvedValue({ written: [], public: {} } as never);
  vi.mocked(consoleApi.getSolvePoolStatus).mockResolvedValue({
    configured: false,
    entries: [],
  } as never);
  vi.mocked(consoleApi.listSolvePoolProbes).mockResolvedValue({ items: [] } as never);
});

describe("V2.0.6：池健康检测与权重（需求⑧⑪）", () => {
  it("池区有检测健康按钮；点击后调探测接口、渲染结果并刷新繁忙度", async () => {
    const probeItems = [
      {
        label: "千问A",
        model: "qwen3.8-flash",
        ok: true,
        reachable: true,
        latency_ms: 100,
        error_kind: "ok",
        message: "通道连通",
        checked_at: "2026-12-14T12:00:00+00:00",
        status: 200,
      },
      {
        label: "千问B",
        model: "glm-4-flash",
        ok: false,
        reachable: false,
        latency_ms: null,
        error_kind: "unreachable",
        message: "接口不可达",
        checked_at: "2026-12-14T12:00:00+00:00",
        status: null,
      },
    ];
    vi.mocked(consoleApi.probeSolvePool).mockResolvedValue({ items: probeItems } as never);
    // 探测成功后 refresh() 会回读缓存：后端探测即写缓存，替身保持一致。
    vi.mocked(consoleApi.listSolvePoolProbes).mockResolvedValue({ items: probeItems } as never);
    const wrapper = mount(AdminSolveView);
    await flushPromises();

    const btn = wrapper.find("[data-test='solve-pool-probe']");
    expect(btn.exists()).toBe(true);
    await btn.trigger("click");
    await flushPromises();
    expect(consoleApi.probeSolvePool).toHaveBeenCalledTimes(1);

    const rows = wrapper.findAll("[data-test='solve-pool-probe-row']");
    expect(rows.length).toBe(2);
    expect(rows[0].text()).toContain("健康");
    expect(rows[0].text()).toContain("千问A");
    expect(rows[1].text()).toContain("不可达");
    expect(rows[1].text()).toContain("接口不可达");
    // 探通即解除冷却：探测后 refresh() 会再读一次探测缓存（挂载 1 + 探测后 1）。
    expect(consoleApi.listSolvePoolProbes).toHaveBeenCalledTimes(2);
    // 泄漏门禁：结果区不渲染接口地址与 Key。
    expect(wrapper.find("[data-test='solve-pool-probe-list']").text()).not.toContain("sk-");
    expect(wrapper.find("[data-test='solve-pool-probe-list']").text()).not.toContain("http");
    wrapper.unmount();
  });

  it("进页读缓存渲染探测结果；探测失败如实报错不清空不崩页", async () => {
    vi.mocked(consoleApi.listSolvePoolProbes).mockResolvedValue({
      items: [
        {
          label: "千问A",
          model: "qwen3.8-flash",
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
    vi.mocked(consoleApi.probeSolvePool).mockRejectedValue(new Error("网络异常"));
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    expect(wrapper.findAll("[data-test='solve-pool-probe-row']").length).toBe(1);

    await wrapper.find("[data-test='solve-pool-probe']").trigger("click");
    await flushPromises();
    // 失败不清空既有结果、不整页报错。
    expect(wrapper.findAll("[data-test='solve-pool-probe-row']").length).toBe(1);
    expect(wrapper.find("[data-test='solve-group-pool']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("每条池条目权重可编辑（1–100），保存载荷携带新权重（需求⑪钉住）", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    const row = wrapper.findAll("[data-test='solve-pool-row']")[0]!;
    const weight = row.find("[data-test='solve-pool-weight']");
    expect((weight.element as HTMLInputElement).value).toBe("2");
    expect(weight.attributes("min")).toBe("1");
    expect(weight.attributes("max")).toBe("100");
    await weight.setValue("7");
    const save = wrapper.find("[data-test='solve-save']");
    await save.trigger("click");
    await flushPromises();
    expect(adminApi.putConfig).toHaveBeenCalled();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0] as Record<string, unknown>;
    const pool = payload.solve_model_pool as { model: string; weight: number }[];
    expect(pool[0]).toMatchObject({ model: "qwen3.8-flash", weight: 7 });
    wrapper.unmount();
  });
});

describe("加载与分组渲染", () => {
  it("挂载拉配置与通道列表，渲染两个分组卡片；APK 区块已挪走", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    expect(adminApi.getAllConfig).toHaveBeenCalledTimes(1);
    expect(consoleApi.listChannels).toHaveBeenCalledTimes(1);
    expect(wrapper.find("[data-test='solve-group-ai']").exists()).toBe(true);
    expect(wrapper.find("[data-test='solve-group-pool']").exists()).toBe(true);
    // v2.1.1（契约9）：APK 镜像整块挪到站点配置页，本页不得再渲染。
    expect(wrapper.find("[data-test='solve-group-apk']").exists()).toBe(false);
    expect(wrapper.find("[data-test='apk-enabled']").exists()).toBe(false);
    expect(wrapper.find("[data-test='apk-check']").exists()).toBe(false);
    wrapper.unmount();
  });

  it("通道下拉 label 含名称+模型+档位；表单回填配置值", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    const select = wrapper.find("[data-test='solve-channel-select']");
    expect(select.text()).toContain("千问A");
    expect(select.text()).toContain("qwen3.8-flash");
    expect(select.text()).toContain("免费");
    expect((select.element as HTMLSelectElement).value).toBe("ch-1");
    // 桩组件根元素即控件本身（data-test 落在根上），不再嵌套 find。
    const gen = wrapper.find("[data-test='solve-gen-timeout']");
    expect((gen.element as HTMLInputElement).value).toBe("120");
    const hint = wrapper.find("[data-test='solve-hint-timeout']");
    expect((hint.element as HTMLInputElement).value).toBe("45");
    const prompt = wrapper.find("[data-test='solve-system-prompt']");
    expect((prompt.element as HTMLTextAreaElement).value).toBe("你是陪写老师");
    // v2.1.1（契约9）：APK 版本/仓库展示已随区块挪走，本页不再渲染。
    expect(wrapper.find("[data-test='apk-version']").exists()).toBe(false);
    expect(wrapper.find("[data-test='apk-repo']").exists()).toBe(false);
    wrapper.unmount();
  });

  it("模型池回填为行表单（不再要求写 JSON）；空池显示引导", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    const rows = wrapper.findAll("[data-test='solve-pool-row']");
    expect(rows.length).toBe(1);
    const model = rows[0].find("[data-test='solve-pool-model']");
    expect((model.element as HTMLInputElement).value).toBe("qwen3.8-flash");
    const weight = rows[0].find("[data-test='solve-pool-weight']");
    expect((weight.element as HTMLInputElement).value).toBe("2");
    // 旧 JSON 文本框必须已移除。
    expect(wrapper.find("[data-test='solve-pool-json']").exists()).toBe(false);
    wrapper.unmount();

    vi.mocked(adminApi.getAllConfig).mockResolvedValue({
      items: [{ key: "solve_model_pool", value: [] }],
    } as never);
    const w2 = mount(AdminSolveView);
    await flushPromises();
    expect(w2.findAll("[data-test='solve-pool-row']").length).toBe(0);
    expect(w2.find("[data-test='solve-pool-empty']").exists()).toBe(true);
    w2.unmount();
  });
});

describe("保存：PUT /admin/config 批量、键正确", () => {
  it("payload 恰为 solve_* 白名单子集；任何 apk_* 键绝不回提交", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(adminApi.putConfig).toHaveBeenCalledTimes(1);
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0][0];
    expect(Object.keys(payload).sort()).toEqual(
      [
        "solve_ai_channel_id",
        "solve_earn_enabled",
        "solve_earn_times",
        "solve_feedback_enabled",
        "solve_gen_timeout_seconds",
        "solve_hint_timeout_seconds",
        "solve_model_pool",
        "solve_correction_price_credits",
        "solve_ink_enabled",
        "solve_ink_price_credits",
        "solve_practice_price_credits",
        "solve_system_prompt",
        // v4.6.0 商业化。
        "solve_pricing_mode",
        "solve_target_margin",
        "solve_cost_safety",
        "solve_amortize_free",
        "solve_expected_calls",
        "solve_input_cost_per_m",
        "solve_output_cost_per_m",
        "solve_daily_free",
        "solve_daily_free_global_cap",
        "solve_ink_included",
        "solve_ink_unit_cost",
        "solve_ink_expected",
        "solve_pass_enabled",
        "solve_pass_days",
        "solve_pass_daily_cap",
        "solve_pass_expected_ratio",
        "solve_pass_price_credits",
      ].sort(),
    );
    expect(payload.solve_ai_channel_id).toBe("ch-1");
    // v2.0.4：条目恒带深度思考与并发上限（默认 false / 1）。
    expect(payload.solve_model_pool).toEqual([
      { model: "qwen3.8-flash", weight: 2, enable_thinking: false, max_concurrency: 1 },
    ]);
    expect(payload.solve_gen_timeout_seconds).toBe(120);
    expect(payload.solve_hint_timeout_seconds).toBe(45);
    expect(payload.solve_feedback_enabled).toBe(true);
    expect(payload.solve_system_prompt).toBe("你是陪写老师");
    expect(payload.solve_practice_price_credits).toBe(120);
    expect(payload.solve_correction_price_credits).toBe(100);
    // v2.1.1（契约9）：APK 全部键（含开关）都不再由本页提交。
    expect(payload).not.toHaveProperty("apk_mirror_enabled");
    expect(payload).not.toHaveProperty("apk_github_repo");
    expect(payload).not.toHaveProperty("apk_current_version");
    // 保存成功后回读，让表单与服务器生效值一致。
    expect(adminApi.getAllConfig).toHaveBeenCalledTimes(2);
    expect(msg.success).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("没有 SimpleTex 密钥时后台直接提示；填写后随保存提交，留空不提交", async () => {
    vi.mocked(consoleApi.getSolveInkStatus).mockResolvedValue({ switched_on: true, has_credentials: false });
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    const status = wrapper.find("[data-test='solve-ink-status']").text();
    expect(status).toContain("还没有 SimpleTex 密钥");
    await wrapper.find("[data-test='solve-ink-app-id']").setValue(" id-1 ");
    await wrapper.find("[data-test='solve-ink-app-secret']").setValue("sec-1");
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0]![0];
    expect(payload).toMatchObject({ simpletex_app_id: "id-1", simpletex_app_secret: "sec-1" });
    // 保存后清空输入框：再保存一次不会重复提交。
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(vi.mocked(adminApi.putConfig).mock.calls[1]![0]).not.toHaveProperty("simpletex_app_id");
    wrapper.unmount();
  });

  it("清空通道＝空串（跟随默认路由）；超时越界钳到边界", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    await wrapper.find("[data-test='solve-channel-select']").setValue("");
    await wrapper.find("[data-test='solve-gen-timeout']").setValue("999");
    await wrapper.find("[data-test='solve-hint-timeout']").setValue("1");
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0][0];
    expect(payload.solve_ai_channel_id).toBe("");
    expect(payload.solve_gen_timeout_seconds).toBe(180);
    expect(payload.solve_hint_timeout_seconds).toBe(10);
    wrapper.unmount();
  });
});

describe("V2.0.4：模型池行表单", () => {
  it("大题陪写页可修改两种模式的 Credits 定价并提交", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    await wrapper.find("[data-test='solve-practice-price']").setValue("150");
    await wrapper.find("[data-test='solve-correction-price']").setValue("90");
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0][0];
    expect(payload.solve_practice_price_credits).toBe(150);
    expect(payload.solve_correction_price_credits).toBe(90);
    wrapper.unmount();
  });

  it("添加/移除行；模型名没填的空行保存时被过滤", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    expect(wrapper.findAll("[data-test='solve-pool-row']").length).toBe(1);
    await wrapper.find("[data-test='solve-pool-add']").trigger("click");
    await nextTick();
    const rows = wrapper.findAll("[data-test='solve-pool-row']");
    expect(rows.length).toBe(2);
    // 新行全空：保存时过滤，不阻塞、不报警。
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(adminApi.putConfig).toHaveBeenCalledTimes(1);
    expect(vi.mocked(adminApi.putConfig).mock.calls[0][0].solve_model_pool).toEqual([
      { model: "qwen3.8-flash", weight: 2, enable_thinking: false, max_concurrency: 1 },
    ]);
    expect(msg.warning).not.toHaveBeenCalled();
    // 移除第一行后保存＝空池（单通道）。
    await wrapper.findAll("[data-test='solve-pool-remove']")[0].trigger("click");
    await nextTick();
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(vi.mocked(adminApi.putConfig).mock.calls[1][0].solve_model_pool).toEqual([]);
    wrapper.unmount();
  });

  it("傻瓜式填写：地址/名称/模型/Key/深度思考/并发，全部进 payload", async () => {
    vi.mocked(adminApi.getAllConfig).mockResolvedValue({
      items: [{ key: "solve_model_pool", value: [] }],
    } as never);
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    await wrapper.find("[data-test='solve-pool-add']").trigger("click");
    await nextTick();
    const row = wrapper.findAll("[data-test='solve-pool-row']")[0];
    await row.find("[data-test='solve-pool-url']").setValue("https://api.example.com/v1");
    await row.find("[data-test='solve-pool-label']").setValue("千问A");
    await row.find("[data-test='solve-pool-model']").setValue("qwen3.8-max");
    await row.find("[data-test='solve-pool-key']").setValue("sk-my-own-key");
    await row.find("[data-test='solve-pool-thinking']").trigger("click");
    await row.find("[data-test='solve-pool-concurrency']").setValue("99");
    await row.find("[data-test='solve-pool-weight']").setValue("3");
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(vi.mocked(adminApi.putConfig).mock.calls[0][0].solve_model_pool).toEqual([
      {
        model: "qwen3.8-max",
        weight: 3,
        enable_thinking: true,
        max_concurrency: 8, // 越界钳到 8
        label: "千问A",
        api_key: "sk-my-own-key",
        base_url: "https://api.example.com/v1",
      },
    ]);
    wrapper.unmount();
  });

  it("掩码 Key 原样回传＝保留旧 Key；深度思考默认关、并发默认 1", async () => {
    vi.mocked(adminApi.getAllConfig).mockResolvedValue({
      items: [
        {
          key: "solve_model_pool",
          value: [
            {
              model: "m-a",
              weight: 2,
              label: "付费A",
              api_key: "***set***",
              base_url: "",
              enable_thinking: true,
              max_concurrency: 4,
            },
          ],
        },
      ],
    } as never);
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    const row = wrapper.findAll("[data-test='solve-pool-row']")[0];
    expect((row.find("[data-test='solve-pool-key']").element as HTMLInputElement).value).toBe(
      "***set***",
    );
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(vi.mocked(adminApi.putConfig).mock.calls[0][0].solve_model_pool).toEqual([
      {
        model: "m-a",
        weight: 2,
        enable_thinking: true,
        max_concurrency: 4,
        label: "付费A",
        api_key: "***set***",
      },
    ]);
    wrapper.unmount();
  });

  it("繁忙度只读展示：在途/冷却可见；地址与 Key 绝不渲染", async () => {
    vi.mocked(consoleApi.getSolvePoolStatus).mockResolvedValue({
      configured: true,
      entries: [
        {
          label: "千问A",
          model: "qwen3.8-flash",
          weight: 2,
          inflight: 2,
          cooldown_remaining: 0,
          max_concurrency: 3,
          enable_thinking: false,
          has_own_endpoint: true,
          has_own_key: true,
        },
      ],
    } as never);
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    const status = wrapper.find("[data-test='solve-pool-status']");
    expect(status.text()).toContain("在途 2");
    // 门禁一：状态行只有布尔标记，DOM 里不得出现地址或 Key 字样。
    expect(wrapper.text()).not.toContain("https://");
    expect(wrapper.text()).not.toContain("sk-");
    wrapper.unmount();
  });
});

describe("v2.1.1（契约9）：APK 镜像已挪到站点配置页", () => {
  it("即使配置里带 apk_* 键，本页也不渲染、不提交它们", async () => {
    // CONFIG_ITEMS 故意保留 apk_mirror_enabled / apk_current_version：
    // 后端仍会返回这些键，本页必须无视而不是回填/回提交。
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    expect(wrapper.text()).not.toContain("APK 镜像");
    expect(wrapper.find("[data-test='apk-enabled']").exists()).toBe(false);
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    const payload = vi.mocked(adminApi.putConfig).mock.calls[0][0];
    for (const key of Object.keys(payload)) {
      expect(key.startsWith("apk_")).toBe(false);
    }
    wrapper.unmount();
  });
});

describe("开关与反馈接线", () => {
  it("讲后反馈 switch 翻转后按新值提交", async () => {
    const wrapper = mount(AdminSolveView);
    await flushPromises();
    await wrapper.find("[data-test='solve-feedback']").trigger("click");
    await nextTick();
    await wrapper.find("[data-test='solve-save']").trigger("click");
    await flushPromises();
    expect(vi.mocked(adminApi.putConfig).mock.calls[0][0].solve_feedback_enabled).toBe(false);
    wrapper.unmount();
  });
});
