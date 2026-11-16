/**
 * 站点级公开常量。
 *
 * 放在这里而不是散落在各组件里：反馈邮箱同时出现在登录页底部和头像菜单的
 * 反馈弹窗中，两处必须是同一个地址，写两遍迟早改漏一处。
 */

/** 问题反馈邮箱。站长指定，登录页底部与反馈弹窗共用。 */
export const FEEDBACK_EMAIL = "flute1266@qq.com";

/**
 * 生成反馈邮件的 mailto 链接。
 *
 * 预填主题与正文骨架，用户点开邮件客户端就有结构可填 —— 空邮件往往让人
 * 不知从何写起，最后干脆不发。正文里留的是提示占位，不是伪造的内容。
 */
export function feedbackMailto(): string {
  const subject = encodeURIComponent("Flute 问题反馈");
  const body = encodeURIComponent(
    [
      "【出现问题的页面】",
      "",
      "【我做了什么操作】",
      "",
      "【期望看到什么 / 实际看到什么】",
      "",
      "【浏览器与设备】",
      "",
      "（如有截图，可直接把图片拖进这封邮件）",
    ].join("\n"),
  );
  return `mailto:${FEEDBACK_EMAIL}?subject=${subject}&body=${body}`;
}
