/**
 * v4.0.1 回到顶部按钮：滚过约 1.5 屏才出现；deep 模式跟随宿主内部的主滚动区。
 */
import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import ScrollTopButton from "@/components/common/ScrollTopButton.vue";

function box(height: number): HTMLElement {
  const el = document.createElement("div");
  Object.defineProperty(el, "clientHeight", { value: height, configurable: true });
  el.scrollTo = vi.fn() as unknown as HTMLElement["scrollTo"];
  return el;
}

async function scrollTo(el: HTMLElement, top: number): Promise<void> {
  el.scrollTop = top;
  el.dispatchEvent(new Event("scroll"));
  await new Promise((r) => requestAnimationFrame(() => r(null)));
  await nextTick();
}

describe("ScrollTopButton", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("appears after 1.5 screens of the host and scrolls it back", async () => {
    const host = box(400);
    document.body.appendChild(host);
    const wrapper = mount(ScrollTopButton, { props: { target: host }, attachTo: document.body });
    await scrollTo(host, 300);
    expect(wrapper.find("[data-test=scroll-top]").exists()).toBe(false);
    await scrollTo(host, 700);
    expect(wrapper.find("[data-test=scroll-top]").exists()).toBe(true);
    await wrapper.find("[data-test=scroll-top]").trigger("click");
    expect(host.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 0 }));
    wrapper.unmount();
  });

  it("deep mode follows a large inner scroller and ignores small ones", async () => {
    const host = box(500);
    const small = box(120);
    const page = box(480);
    host.append(small, page);
    document.body.appendChild(host);
    const wrapper = mount(ScrollTopButton, { props: { target: host, deep: true }, attachTo: document.body });
    await scrollTo(small, 5000);
    expect(wrapper.find("[data-test=scroll-top]").exists()).toBe(false);
    await scrollTo(page, 1000);
    expect(wrapper.find("[data-test=scroll-top]").exists()).toBe(true);
    await wrapper.find("[data-test=scroll-top]").trigger("click");
    expect(page.scrollTo).toHaveBeenCalled();
    expect(small.scrollTo).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
