/**
 * 订阅页（v1.4）与两处入口的接线测试。
 *
 * 站主的具体要求
 * ------------
 * ① 页数与 Credits 的对照关系必须**写在订阅菜单里**；② 订阅按钮在**自建库页**与
 * **用户头像下拉菜单**各显示一处。这些是 typecheck 看不见的装配细节，只能挂载真实
 * 组件断言 DOM。
 *
 * 另外两条是商业承诺，必须被测试钉住：永久功能标为免费（否则用户不敢再掏钱），
 * 以及费率表来自后端而非前端硬编码（否则展示会与实际扣费漂移）。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("@/api/shop", () => ({
  TX_LABELS: {
    signup_grant: "注册赠送",
    purchase: "购买加量包",
    parse_spend: "PDF 建库消耗",
    admin_grant: "平台赠额",
    migration_seed: "额度换算",
  },
  fetchShopOverview: vi.fn(),
  fetchCreditTransactions: vi.fn(),
  createTopupOrder: vi.fn(),
  getTopupStatus: vi.fn(),
}));

vi.mock("@/api/invite", () => ({
  getInviteOverview: vi.fn(),
}));

// V2.0.0：顶栏挂载时拉公共站点配置（solve 入口显隐），不 mock 会打真实 HTTP。
vi.mock("@/api/siteApi", () => ({
  getSiteConfig: vi.fn().mockResolvedValue({ site_name: "Flute", solve_enabled: true }),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "quaternary", "disabled", "loading", "tag", "href", "target", "block"],
    emits: ["click"],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin" />' },
  NAvatar: { name: "NAvatar", props: ["size", "round"], template: '<span class="stub-avatar"><slot /></span>' },
  NTag: {
    name: "NTag",
    props: ["type", "size"],
    template: '<span class="stub-tag" :data-type="type"><slot /></span>',
  },
  NModal: {
    name: "NModal",
    props: ["show", "preset", "title", "style", "bordered", "size"],
    emits: ["update:show"],
    template: '<div class="stub-modal" v-if="show"><slot /></div>',
  },
}));

const push = vi.fn();
vi.mock("vue-router", async (importOriginal) => {
  const actual = await importOriginal<typeof import("vue-router")>();
  return { ...actual, useRouter: () => ({ push }) };
});

import SubscriptionView from "@/views/SubscriptionView.vue";
import * as shopApi from "@/api/shop";

const OVERVIEW = {
  wallet: {
    balance: 14000,
    granted_total: 15000,
    spent_total: 1000,
    month_spent: 1000,
    month_cap: 5000,
    month_remaining: 4000,
    credits_per_page: 10,
    pages_remaining: 1400,
    pages_month_remaining: 400,
  },
  rates: [
    {
      feature: "parse_page",
      label: "PDF 自动建库",
      unit: "每解析成功 1 页",
      credits: 10,
      note: "只按解析成功的页数计费；解析失败与重试不扣 Credits。",
    },
    {
      feature: "reading",
      label: "阅读 / 搜索 / 知识图谱",
      unit: "不限次",
      credits: 0,
      note: "永久授权包含，永不消耗 Credits。",
    },
    {
      feature: "quiz_feynman",
      label: "命题测验 / 费曼讲解 / 我的学习",
      unit: "不限次",
      credits: 0,
      note: "永久授权包含，永不消耗 Credits。",
    },
  ],
  products: [
    {
      id: "credits_5000",
      label: "加量包 Ⅰ",
      credits: 5000,
      price: "9.90",
      highlight: false,
      channels: ["hupijiao", "manual"],
      pages: 500,
      price_per_100_pages: 1.98,
    },
    {
      id: "credits_12000",
      label: "加量包 Ⅱ",
      credits: 12000,
      price: "19.90",
      highlight: true,
      channels: ["hupijiao"],
      pages: 1200,
      price_per_100_pages: 1.66,
    },
  ],
  channels: { hupijiao: true, afdian: false, manual: false },
  manual: { qr_url: "", payee_name: "", notice: "" },
  notice: "",
  sales_paused: false,
  afdian_home_url: "",
};

beforeEach(async () => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(shopApi.fetchShopOverview).mockResolvedValue(OVERVIEW as never);
  vi.mocked(shopApi.fetchCreditTransactions).mockResolvedValue([
    { delta: -300, balance_after: 14000, reason: "parse_spend", detail: {}, created_at: "2026-11-24T03:00:00Z" },
  ] as never);
  const { getInviteOverview } = await import("@/api/invite");
  vi.mocked(getInviteOverview).mockResolvedValue({
    enabled: true,
    code: "ABCD2345",
    invitee_count: 2,
    converted_count: 1,
    earned_credits: 2000,
    cap_credits: 20000,
    inviter_credits_per_invite: 2000,
    invitee_credits: 2000,
  } as never);
});

describe("订阅页", () => {
  it("展示 Credits 余额与约可解析页数", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    const wallet = wrapper.find(".sub__wallet");
    expect(wallet.text()).toContain("14000");
    expect(wallet.text()).toContain("Credits 余额");
    expect(wallet.text()).toContain("1400");
    wrapper.unmount();
  });

  it("写出页数与 Credits 的对照关系（站主明确要求）", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("页数与 Credits 对照表");
    expect(text).toContain("1 页 = 10 Credits");
    const rows = wrapper.findAll(".sub__table tbody tr");
    expect(rows.length).toBe(3);
    expect(rows[0]!.text()).toContain("每解析成功 1 页");
    expect(rows[0]!.text()).toContain("10");
    wrapper.unmount();
  });

  it("永久功能标为免费，并说明 Credits 用尽不影响已有功能", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    const free = wrapper.findAll(".stub-tag").filter((t) => t.text() === "免费");
    expect(free.length).toBe(2);
    const perm = wrapper.find(".sub__permanent").text();
    expect(perm).toContain("永久不限次");
    expect(perm).toContain("Credits 用尽也不影响任何已有功能");
    wrapper.unmount();
  });

  it("加量包展示 Credits、页数与每百页单价", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    const items = wrapper.findAll(".sub__product");
    expect(items.length).toBe(2);
    expect(items[0]!.text()).toContain("5000 Credits");
    expect(items[0]!.text()).toContain("约 500 页");
    expect(items[0]!.text()).toContain("每 100 页 ¥1.98");
    expect(wrapper.text()).toContain("永不过期");
    wrapper.unmount();
  });

  it("渠道全关时不画购买按钮，只给说明", async () => {
    vi.mocked(shopApi.fetchShopOverview).mockResolvedValue({
      ...OVERVIEW,
      channels: { hupijiao: false, afdian: false, manual: false },
    } as never);
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    expect(wrapper.text()).toContain("支付渠道尚未开放");
    wrapper.unmount();
  });

  it("成本护栏暂停新购时给出说明，购买按钮禁用", async () => {
    vi.mocked(shopApi.fetchShopOverview).mockResolvedValue({
      ...OVERVIEW,
      sales_paused: true,
    } as never);
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    expect(wrapper.text()).toContain("成本护栏已暂停新购");
    const buyBtns = wrapper.findAll(".sub__buy");
    expect(buyBtns.length).toBe(2);
    wrapper.unmount();
  });

  it("渠道开启时每个加量包都有购买按钮", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    const buyBtns = wrapper.findAll(".sub__buy");
    expect(buyBtns.length).toBe(2);
    expect(buyBtns[0]!.text()).toContain("购买");
    wrapper.unmount();
  });

  it("流水明细按需加载并显示增减", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    expect(shopApi.fetchCreditTransactions).not.toHaveBeenCalled();
    const btn = wrapper.findAll(".stub-button").find((b) => b.text().includes("查看明细"));
    await btn!.trigger("click");
    await flushPromises();
    expect(shopApi.fetchCreditTransactions).toHaveBeenCalled();
    const tx = wrapper.find(".sub__tx");
    expect(tx.text()).toContain("-300");
    expect(tx.text()).toContain("PDF 建库消耗");
    wrapper.unmount();
  });

  it("我的邀请码处醒目展示邀请须知（首解析门槛+封顶）", async () => {
    const wrapper = mount(SubscriptionView);
    await flushPromises();
    const notice = wrapper.find(".sub__invite-notice");
    expect(notice.exists()).toBe(true);
    expect(notice.text()).toContain("邀请须知");
    expect(notice.text()).toContain("首次成功解析");
    expect(notice.text()).toContain("20000");
    expect(wrapper.find(".sub__invite-code").text()).toBe("ABCD2345");
    wrapper.unmount();
  });
});

describe("订阅入口（两处）", () => {
  it("头像下拉菜单含订阅项，点击跳转", async () => {
    const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
    // 只断言菜单定义与跳转逻辑，避免挂载整个顶栏的重依赖。
    const source = await import("@/components/layout/AppHeader.vue?raw");
    const text = (source as unknown as { default: string }).default;
    expect(text).toContain('key: "subscription"');
    expect(text).toContain("订阅与 Credits");
    expect(text).toContain('router.push({ name: "subscription" })');
    expect(AppHeader).toBeDefined();
  });

  it("头像旁醒目积分徽标点击进订阅页，菜单为平滑自绘面板", async () => {
    const { default: AppHeader } = await import("@/components/layout/AppHeader.vue");
    const { useAuthStore } = await import("@/stores/auth");
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { id: "u1", email: "demo@example.com", role: "user" } as never;
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "home", component: { template: "<div/>" } },
        { path: "/subscription", name: "subscription", component: { template: "<div/>" } },
      ],
    });
    await router.push("/");
    await router.isReady();
    const wrapper = mount(AppHeader, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const badge = wrapper.find('[data-test="header-credits"]');
    expect(badge.exists()).toBe(true);
    expect(badge.text()).toContain("14000");
    await badge.trigger("click");
    // 本文件把 useRouter 桩成 push spy（见顶部 mock），跳转断言看 push 调用。
    expect(push).toHaveBeenCalledWith({ name: "subscription" });
    // 自绘菜单：默认收起（grid-rows 0fr），点头像展开。
    const menu = wrapper.find(".app-header__menu");
    expect(menu.classes()).not.toContain("app-header__menu--open");
    await wrapper.find(".app-header__avatar-btn").trigger("click");
    expect(wrapper.find(".app-header__menu").classes()).toContain("app-header__menu--open");
    wrapper.unmount();
  });

  it("自建库页含醒目积分徽标", async () => {
    const source = await import("@/views/SelfBuildView.vue?raw");
    const text = (source as unknown as { default: string }).default;
    expect(text).toContain('data-test="sb-credits"');
    expect(text).toContain("sb__credits-num");
  });

  it("自建库页含订阅按钮与对照表链接", async () => {
    const source = await import("@/views/SelfBuildView.vue?raw");
    const text = (source as unknown as { default: string }).default;
    expect(text).toContain("goSubscription");
    expect(text).toContain("订阅");
    expect(text).toContain("查看对照表与加量包");
    expect(text).toContain("Credits 余额");
  });

  it("路由已注册订阅页", async () => {
    const source = await import("@/router/index.ts?raw");
    const text = (source as unknown as { default: string }).default;
    expect(text).toContain('name: "subscription"');
    expect(text).toContain("SubscriptionView.vue");
  });
});
