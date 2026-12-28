/**
 * v4.2.0 后台「官网宣传页页脚」卡片：读出当前内容、增删排序后整体保存、换/恢复二维码。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const success = vi.fn();
const error = vi.fn();
vi.mock("naive-ui", async (orig) => ({
  ...(await orig<typeof import("naive-ui")>()),
  useMessage: () => ({ success, error }),
}));

vi.mock("@/api/adminApi", () => ({
  getLandingFooter: vi.fn(),
  saveLandingFooter: vi.fn(),
  uploadLandingQr: vi.fn(),
  resetLandingQr: vi.fn(),
}));

import { getLandingFooter, resetLandingQr, saveLandingFooter, uploadLandingQr } from "@/api/adminApi";
import LandingFooterCard from "@/components/admin/LandingFooterCard.vue";

const FOOTER = {
  title: "联系我们",
  items: [
    { label: "邮箱：", value: "a@b.c", url: "" },
    { label: "B站：", value: "K", url: "" },
  ],
  qr_url: "",
};

beforeEach(() => {
  vi.mocked(getLandingFooter).mockResolvedValue(structuredClone(FOOTER));
  vi.mocked(saveLandingFooter).mockResolvedValue({});
});

describe("LandingFooterCard", () => {
  it("显示当前内容；没上传时预览默认二维码", async () => {
    const w = mount(LandingFooterCard);
    await flushPromises();
    expect(w.findAll('[data-test="landing-row"]')).toHaveLength(2);
    expect(w.find('[data-test="landing-qr-preview"]').attributes("src")).toBe("/home/qq-qr.jpg");
  });

  it("下移、删除、添加后保存：空行丢弃，顺序按界面", async () => {
    const w = mount(LandingFooterCard);
    await flushPromises();
    await w.findAll('[aria-label="下移"]')[0]!.trigger("click");
    await w.find('[data-test="landing-add"]').trigger("click");
    expect(w.findAll('[data-test="landing-row"]')).toHaveLength(3);
    await w.find('[data-test="landing-save"]').trigger("click");
    await flushPromises();
    expect(saveLandingFooter).toHaveBeenCalledWith({
      title: "联系我们",
      items: [
        { label: "B站：", value: "K", url: "" },
        { label: "邮箱：", value: "a@b.c", url: "" },
      ],
    });
    expect(success).toHaveBeenCalled();
  });

  it("上传二维码后预览换成新图，恢复默认后回到默认图", async () => {
    vi.mocked(uploadLandingQr).mockResolvedValue({ ...FOOTER, qr_url: "/api/v1/site/landing-qr?v=9" });
    vi.mocked(resetLandingQr).mockResolvedValue({ ...FOOTER, qr_url: "" });
    const w = mount(LandingFooterCard);
    await flushPromises();
    const input = w.find('[data-test="landing-qr-input"]');
    const file = new File([new Uint8Array([0x89, 0x50])], "q.png", { type: "image/png" });
    Object.defineProperty(input.element, "files", { value: [file], configurable: true });
    await input.trigger("change");
    await flushPromises();
    expect(uploadLandingQr).toHaveBeenCalledWith(file);
    expect(w.find('[data-test="landing-qr-preview"]').attributes("src")).toBe("/api/v1/site/landing-qr?v=9");
    const reset = w.findAll("button").find((b) => b.text() === "恢复默认")!;
    await reset.trigger("click");
    await flushPromises();
    expect(w.find('[data-test="landing-qr-preview"]').attributes("src")).toBe("/home/qq-qr.jpg");
  });
});
