/**
 * 阿里云验证码前端封装的行为约束。
 *
 * 这里要守住的是**未开启时零影响**这条线：站长还没开通验证码服务时，
 * 登录页必须与接入前一模一样 —— 不加载外部脚本、不改按钮行为、发码照常。
 * 一旦这条线破了，所有未配置验证码的部署都会登录不了。
 *
 * 另一条线是**不能重复发码**：SDK 接管按钮后会在验证通过时回调业务动作，
 * 如果点击处理里又主动发一次，用户会收到两封邮件、第二封让第一封失效。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

import { __resetCaptchaState, runWithCaptcha, setupCaptcha } from "@/composables/useAliyunCaptcha";

const OFF = {
  enabled: false,
  sceneId: "",
  prefix: "",
  region: "cn",
  button: "#btn",
  element: "#el",
};

const ON = {
  enabled: true,
  sceneId: "scene-1",
  prefix: "pref-1",
  region: "cn",
  button: "#btn",
  element: "#el",
};

describe("阿里云验证码封装", () => {
  beforeEach(() => {
    __resetCaptchaState();
    document.head.querySelectorAll("script").forEach((s) => s.remove());
    delete window.initAliyunCaptcha;
    delete window.AliyunCaptchaConfig;
  });

  it("未开启时直接执行动作，且不注入任何外部脚本", async () => {
    const action = vi.fn().mockResolvedValue({ captchaResult: true, bizResult: true });

    await runWithCaptcha(OFF, action);

    expect(action).toHaveBeenCalledExactlyOnceWith("");
    expect(document.head.querySelectorAll("script").length).toBe(0);
  });

  it("开关开着但缺场景配置时，退化为直接执行而不是卡住", async () => {
    const action = vi.fn().mockResolvedValue({ captchaResult: true, bizResult: true });

    await runWithCaptcha({ ...ON, sceneId: "" }, action);

    expect(action).toHaveBeenCalledExactlyOnceWith("");
  });

  it("开启时由 SDK 接管，点击处理不再自己发一次", async () => {
    const action = vi.fn().mockResolvedValue({ captchaResult: true, bizResult: true });
    // 模拟脚本已就绪：initAliyunCaptcha 存在即视为可初始化。
    window.initAliyunCaptcha = vi.fn();
    // 让 loadScript 立即成功，避免测试等待真实网络。
    vi.spyOn(document.head, "appendChild").mockImplementation(((node: Node) => {
      const el = node as HTMLScriptElement;
      if (el.tagName === "SCRIPT") setTimeout(() => el.onload?.(new Event("load")), 0);
      return node;
    }) as typeof document.head.appendChild);

    await setupCaptcha(ON, action);
    await runWithCaptcha(ON, action);

    // 初始化一次，且业务动作没有被主动执行 —— 它只能由 SDK 回调触发。
    expect(window.initAliyunCaptcha).toHaveBeenCalledTimes(1);
    expect(action).not.toHaveBeenCalled();
  });

  it("初始化时把场景与身份标交给 SDK", async () => {
    const action = vi.fn().mockResolvedValue({ captchaResult: true, bizResult: true });
    const init = vi.fn();
    window.initAliyunCaptcha = init;
    vi.spyOn(document.head, "appendChild").mockImplementation(((node: Node) => {
      const el = node as HTMLScriptElement;
      if (el.tagName === "SCRIPT") setTimeout(() => el.onload?.(new Event("load")), 0);
      return node;
    }) as typeof document.head.appendChild);

    await setupCaptcha(ON, action);

    expect(window.AliyunCaptchaConfig).toEqual({ region: "cn", prefix: "pref-1" });
    const opts = init.mock.calls[0][0] as Record<string, unknown>;
    expect(opts.SceneId).toBe("scene-1");
    expect(opts.button).toBe("#btn");
    expect(opts.element).toBe("#el");
  });
});
