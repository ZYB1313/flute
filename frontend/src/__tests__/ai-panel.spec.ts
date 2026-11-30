/**
 * AI 面板组件：把 store 状态机接到 DOM 的装配测试。
 *
 * 为什么测「接线」而不是测「渲染好不好看」
 * ------------------------------------
 * store 的状态机已由 ai-store.spec.ts 钉住；这里测的是**组件有没有把那些状态正确
 * 映射到 DOM**——这正是 typecheck 与 build 看不见、而 P1-2 交接文档反复强调的
 * 「接线类 bug」：排队时该显示位次、出字时该有打字光标、错误时该有「点击重试」
 * 按钮且点了要真的调 store、输入框该双向绑定到 store.input（草稿不丢）。
 *
 * naive-ui 按既有惯例逐个 stub：真实库每次 mount 要几秒，而这些断言测的是行为不是
 * 绘制。**注意**：一旦用工厂替换整个 naive-ui 模块，组件 import 的任何未列出的组件
 * 都会在 setup 阶段抛错（stubs 救不了已被工厂替换的模块），所以组件用到的每个
 * naive 组件都必须在下面列出来。
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// mock 掉 SSE 层：组件测试不该真的发 fetch。store 用真实实现（它的状态机是被测对象
// 的一部分——组件必须正确反映 store 状态）。
vi.mock("@/api/aiStream", () => ({
  streamChat: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "disabled", "quaternary", "text"],
    emits: ["click"],
    template: '<button class="stub-button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin"><slot /></div>' },
  NInput: {
    // 忠实复刻真实 naive-ui NInput 的契约：prop 是 `value`、事件是 `update:value`
    // （即 `v-model:value`）。若这里写成 `modelValue`/`update:modelValue`，组件的
    // `v-model:value` 就绑不上，测试会对着一个假的 API 通过 —— 而那正是要防的。
    name: "NInput",
    props: ["value", "type", "placeholder", "disabled", "autosize"],
    emits: ["update:value"],
    template:
      '<textarea class="stub-input" :value="value" :disabled="disabled" @input="$emit(\'update:value\', $event.target.value)"></textarea>',
  },
}));

import { streamChat, type AiStreamEvent } from "@/api/aiStream";
import AiPanel from "@/components/ai/AiPanel.vue";
import { useAiStore } from "@/stores/ai";

const mockedStreamChat = vi.mocked(streamChat);

/**
 * 造一个把给定事件依次吐出的假 SSE 流。
 *
 * Args:
 *   events: 事件序列；Error 实例则在该处抛出。
 *
 * Returns:
 *   AsyncGenerator<AiStreamEvent>: 假流。
 */
function fakeStream(events: (AiStreamEvent | Error)[]): AsyncGenerator<AiStreamEvent> {
  return (async function* () {
    for (const item of events) {
      if (item instanceof Error) {
        throw item;
      }
      yield item;
    }
  })();
}

/**
 * 挂起直到 abort（健壮版：已 aborted 的信号不会补发事件，见 ai-store.spec.ts）。
 *
 * Args:
 *   signal: 取消信号。
 *
 * Returns:
 *   Promise<void>: abort 时 resolve。
 */
function hangUntilAbort(signal?: AbortSignal): Promise<void> {
  return new Promise<void>((resolve) => {
    if (!signal || signal.aborted) {
      resolve();
      return;
    }
    signal.addEventListener("abort", () => resolve(), { once: true });
  });
}

beforeEach(() => {
  // v1.7 需求4：AI 文本渲染有 ~100ms trailing 节流，假定时器让断言可推进节流窗。
  vi.useFakeTimers();
  setActivePinia(createPinia());
  localStorage.clear();
  mockedStreamChat.mockReset();
  // 发送前提：已进入某本书（C4 按书检索，slug 是后端必填路径参数）。
  useAiStore().setSpace("book-a");
});

afterEach(() => {
  vi.useRealTimers();
});

/** 推进 AI 渲染节流窗并冲刷 DOM 更新。 */
async function flushAiRender(): Promise<void> {
  await vi.advanceTimersByTimeAsync(150);
  await flushPromises();
}

describe("AiPanel 消息渲染", () => {
  it("把 store 的对话历史渲染成气泡", async () => {
    mockedStreamChat.mockReturnValue(
      fakeStream([{ type: "delta", text: "回答内容" }, { type: "done" }]),
    );
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("问题");

    await store.send();
    await flushPromises();
    await flushAiRender();

    // v1.7 需求4：assistant 走 v-html 渲染，wrapper.text() 不含 v-html 内容，
    // 改读 DOM textContent。
    const text = wrapper.element.textContent ?? "";
    expect(text).toContain("问题");
    expect(text).toContain("回答内容");
  });

  it("streaming 中显示打字光标占位（K2）", async () => {
    // 挂起在流中途，让 streaming 状态可被确定性地观察。
    mockedStreamChat.mockImplementation((params) => {
      return (async function* () {
        yield { type: "delta", text: "半" } as AiStreamEvent;
        await hangUntilAbort(params.signal);
      })();
    });
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("streaming"));
    await flushPromises();

    expect(wrapper.find(".ai-panel__cursor").exists()).toBe(true);

    store.cancel();
    await pending;
  });

  it("排队时显示位次而不是死文字（K2：绝不用静态死文字）", async () => {
    mockedStreamChat.mockImplementation((params) => {
      return (async function* () {
        yield { type: "queued", position: 3 } as AiStreamEvent;
        await hangUntilAbort(params.signal);
      })();
    });
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("queued"));
    await flushPromises();

    const text = wrapper.text();
    // 位次可知 → 显示「前面约 3 个请求」（A5 的措辞）。
    expect(text).toContain("3");
    expect(wrapper.find(".ai-panel__queue").exists()).toBe(true);

    store.cancel();
    await pending;
  });

  it("排队但位次未知时只显示「正在排队」，不编数字（A5）", async () => {
    mockedStreamChat.mockImplementation((params) => {
      return (async function* () {
        yield { type: "queued", position: null } as AiStreamEvent;
        await hangUntilAbort(params.signal);
      })();
    });
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("queued"));
    await flushPromises();

    const text = wrapper.text();
    expect(text).toContain("正在排队");
    // 不能出现一个编造的位次数字。
    expect(text).not.toMatch(/前面约\s*\d+/);

    store.cancel();
    await pending;
  });
});

describe("AiPanel 输入与草稿（K1）", () => {
  it("输入框双向绑定到 store.input", async () => {
    mockedStreamChat.mockReturnValue(fakeStream([{ type: "done" }]));
    const wrapper = mount(AiPanel);
    const store = useAiStore();

    const textarea = wrapper.find(".stub-input");
    await textarea.setValue("正在打的字");

    expect(store.input).toBe("正在打的字");
  });

  it("点发送按钮触发 store.send", async () => {
    mockedStreamChat.mockReturnValue(
      fakeStream([{ type: "delta", text: "答" }, { type: "done" }]),
    );
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("问题");
    await flushPromises();

    await wrapper.find(".ai-panel__send").trigger("click");
    await flushPromises();

    expect(mockedStreamChat).toHaveBeenCalledTimes(1);
    expect(store.messages.some((m) => m.content === "答")).toBe(true);
  });

  it("输入为空时发送按钮禁用（不发空请求）", async () => {
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("");
    await flushPromises();

    const send = wrapper.find(".ai-panel__send");
    expect((send.element as HTMLButtonElement).disabled).toBe(true);
  });

  it("streaming 时输入框禁用，防止边出字边改", async () => {
    mockedStreamChat.mockImplementation((params) => {
      return (async function* () {
        yield { type: "delta", text: "半" } as AiStreamEvent;
        await hangUntilAbort(params.signal);
      })();
    });
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("streaming"));
    await flushPromises();

    expect((wrapper.find(".stub-input").element as HTMLTextAreaElement).disabled).toBe(true);

    store.cancel();
    await pending;
  });
});

describe("AiPanel 错误与重试（门禁 6 / A9）", () => {
  it("error 态显示人话错误与「点击重试」按钮", async () => {
    // 两次都失败 → store 落到 error 态，error 文案是「回答中断，请点击重试」。
    const { ApiError } = await import("@/api/client");
    mockedStreamChat
      .mockReturnValueOnce(fakeStream([new ApiError("x", -1, null, null)]))
      .mockReturnValueOnce(fakeStream([new ApiError("x", -1, null, null)]));
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("问题");

    await store.send();
    await flushPromises();

    expect(store.status).toBe("error");
    expect(wrapper.text()).toContain("回答中断");
    expect(wrapper.find(".ai-panel__retry").exists()).toBe(true);
  });

  it("点「点击重试」重新发送，且用户不必重打输入（输入已保留）", async () => {
    const { ApiError } = await import("@/api/client");
    // 第一次连接失败，重试也失败 → error 态、输入被 store 恢复。
    mockedStreamChat
      .mockReturnValueOnce(fakeStream([new ApiError("x", -1, null, null)]))
      .mockReturnValueOnce(fakeStream([new ApiError("x", -1, null, null)]))
      // 点重试后的这一次：成功。
      .mockReturnValueOnce(fakeStream([{ type: "delta", text: "终于答出来了" }, { type: "done" }]));
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("不能丢的问题");

    await store.send();
    await flushPromises();
    expect(store.input).toBe("不能丢的问题"); // 失败后输入已恢复

    await wrapper.find(".ai-panel__retry").trigger("click");
    await flushPromises();
    await flushAiRender();

    expect(mockedStreamChat).toHaveBeenCalledTimes(3);
    expect(store.status).toBe("idle");
    expect(wrapper.element.textContent ?? "").toContain("终于答出来了");
  });
});

describe("AiPanel 取消（K2）", () => {
  it("streaming/queued 时显示取消按钮，点击中止流", async () => {
    mockedStreamChat.mockImplementation((params) => {
      return (async function* () {
        yield { type: "delta", text: "半" } as AiStreamEvent;
        await hangUntilAbort(params.signal);
      })();
    });
    const wrapper = mount(AiPanel);
    const store = useAiStore();
    store.setInput("hi");

    const pending = store.send();
    await vi.waitFor(() => expect(store.status).toBe("streaming"));
    await flushPromises();

    const cancelBtn = wrapper.find(".ai-panel__cancel");
    expect(cancelBtn.exists()).toBe(true);
    await cancelBtn.trigger("click");
    await pending;

    expect(store.status).toBe("idle");
  });

  it("idle 态不显示取消按钮", () => {
    mockedStreamChat.mockReturnValue(fakeStream([{ type: "done" }]));
    const wrapper = mount(AiPanel);

    expect(wrapper.find(".ai-panel__cancel").exists()).toBe(false);
  });
});
