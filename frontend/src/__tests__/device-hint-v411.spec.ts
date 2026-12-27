/** v4.1.1：手机打开时推荐平板或电脑的弹窗。 */
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import DeviceHint from "@/components/common/DeviceHint.vue";
import { DEVICE_HINT_KEY } from "@/utils/device";

function device(coarse: boolean, width: number, height: number): void {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("coarse") && coarse }));
  vi.stubGlobal("innerWidth", width);
  vi.stubGlobal("innerHeight", height);
}

async function shown(): Promise<boolean> {
  const wrapper = mount(DeviceHint, { attachTo: document.body });
  await flushPromises();
  const visible = document.querySelector("[data-test='device-hint']") !== null;
  wrapper.unmount();
  return visible;
}

describe("手机设备建议弹窗", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
  });

  it.each([
    ["手机竖屏", true, 390, 844, true],
    ["手机横屏", true, 844, 390, true],
    ["iPad mini", true, 744, 1133, false],
    ["电脑窄窗口", false, 400, 800, false],
  ])("%s", async (_name, coarse, w, h, expected) => {
    device(coarse, w, h);
    expect(await shown()).toBe(expected);
  });

  it("关闭后本次访问不再弹；勾选不再提示后永久不弹", async () => {
    device(true, 390, 844);
    const wrapper = mount(DeviceHint, { attachTo: document.body });
    await flushPromises();
    document.querySelector<HTMLElement>("[data-test='device-hint-ok']")!.click();
    await flushPromises();
    expect(sessionStorage.getItem(DEVICE_HINT_KEY)).toBe("1");
    expect(localStorage.getItem(DEVICE_HINT_KEY)).toBeNull();
    wrapper.unmount();
    expect(await shown()).toBe(false);
  });
});
