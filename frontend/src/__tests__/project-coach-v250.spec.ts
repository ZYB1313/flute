/** v2.5.0: blocker-grounded coach and explicit "save AI idea as canvas card". */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/projectCoach", () => ({ streamProjectCoach: vi.fn() }));

import { streamProjectCoach } from "@/api/projectCoach";
import ProjectCoachPanel from "@/components/project/ProjectCoachPanel.vue";
import { useProjectStore } from "@/stores/project";
import type { Project } from "@/types/project";

const streamMock = vi.mocked(streamProjectCoach);

function project(): Project {
  return {
    id: "proj-1",
    title: "电赛电源设计",
    source: "课程设计",
    blockers: [
      {
        id: "blk-1",
        title: "输出纹波压不下来",
        source: "电源实验",
        status: "asking",
        work: "增大电容后纹波仍偏大",
        nextStep: "",
        refs: ["纹波 · 电力电子"],
        createdAt: "2026-12-20T00:00:00Z",
      },
    ],
    ideas: [],
    log: [],
    createdAt: "2026-12-20T00:00:00Z",
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  vi.clearAllMocks();
});

describe("AI idea cards on the project canvas", () => {
  it("saves an AI answer as an idea card with a readable title", () => {
    const store = useProjectStore();
    const pid = store.createProject("电赛电源设计");
    const bid = store.addBlocker(pid, "输出纹波压不下来");
    const ideaId = store.addIdea(pid, {
      blockerId: bid,
      content: "## 先分清两种纹波\n\n先看低频纹波与开关尖峰是不是同一来源。",
    });
    expect(ideaId).toBeTruthy();
    expect(store.projects[0]?.ideas[0]).toMatchObject({
      title: "先分清两种纹波",
      blockerId: bid,
    });
    expect(store.projects[0]?.ideas[0]?.content).toContain("低频纹波");

    expect(store.useIdeaAsNextStep(pid, ideaId)).toBe(true);
    expect(store.projects[0]?.blockers[0]?.nextStep).toBe("先分清两种纹波");
    expect(store.projects[0]?.blockers[0]?.status).toBe("asking");
    expect(store.projects[0]?.log.some((entry) => entry.text.includes("把 AI 想法"))).toBe(true);
    store.removeIdea(pid, ideaId);
    expect(store.projects[0]?.ideas).toHaveLength(0);
  });
});

describe("ProjectCoachPanel", () => {
  it("sends current work/next step/refs and only emits saveIdea when the learner clicks", async () => {
    streamMock.mockImplementation(async function* () {
      yield { type: "delta", text: "先把低频纹波和开关尖峰分开测，再判断该改哪里。" };
      yield { type: "done" };
    } as never);
    const data = project();
    data.blockers[0]!.nextStep = "检查电感饱和电流";
    const wrapper = mount(ProjectCoachPanel, {
      props: { project: data, blocker: data.blockers[0]! },
      global: {
        stubs: { AiMarkdown: { props: ["text"], template: "<div class='md-stub'>{{ text }}</div>" } },
      },
    });
    await wrapper.find('[data-test="coach-input"]').setValue("我卡在纹波这一步，该先查什么？");
    await wrapper.find('[data-test="coach-send"]').trigger("click");
    await flushPromises();
    expect(streamMock).toHaveBeenCalledTimes(1);
    const sent = streamMock.mock.calls[0]?.[0];
    expect(sent?.blocker.title).toBe("输出纹波压不下来");
    expect(sent?.blocker.work).toBe("增大电容后纹波仍偏大");
    expect(sent?.blocker.next_step).toBe("检查电感饱和电流");
    expect(sent?.blocker.refs).toEqual(["纹波 · 电力电子"]);
    expect(sent?.messages.at(-1)).toEqual({
      role: "user",
      content: "我卡在纹波这一步，该先查什么？",
    });
    expect(wrapper.text()).toContain("先把低频纹波和开关尖峰分开测");
    expect(wrapper.emitted("saveIdea")).toBeUndefined();

    await wrapper.find('[data-test="coach-save-idea-1"]').trigger("click");
    expect(wrapper.emitted("saveIdea")).toEqual([
      [
        {
          blockerId: "blk-1",
          content: "先把低频纹波和开关尖峰分开测，再判断该改哪里。",
        },
      ],
    ]);
    expect(wrapper.find('[data-test="coach-save-idea-1"]').text()).toContain("已收进画板");
  });

  it("shows a safe error and keeps the question when the stream reports one", async () => {
    streamMock.mockImplementation(async function* () {
      yield { type: "error", text: "回答中断，请点击重试" };
    } as never);
    const data = project();
    const wrapper = mount(ProjectCoachPanel, {
      props: { project: data, blocker: data.blockers[0]! },
      global: { stubs: { AiMarkdown: true } },
    });
    await wrapper.find('[data-test="coach-input"]').setValue("下一步是什么？");
    await wrapper.find('[data-test="coach-send"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-test="coach-error"]').text()).toContain("回答中断");
    expect(wrapper.text()).toContain("下一步是什么？");
    expect(wrapper.find('[data-test="coach-send"]').attributes("disabled")).toBeDefined();
    await wrapper.find('[data-test="coach-input"]').setValue("再问一次");
    expect(wrapper.find('[data-test="coach-send"]').attributes("disabled")).toBeUndefined();
  });
});
