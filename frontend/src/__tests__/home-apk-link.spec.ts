/**
 * 官网静态页 APK 下载链路契约（V2.0.5）：
 * 本站是唯一下载通路——按钮初始 href 即站内直链，脚本不得残留 GitHub 回退
 * （fromGithub / RAW_ROOT / REPO_PAGE / 仓库页链接）；失败态文案为「重试下载」
 * ＋「安装包正在准备中，请稍后重试」。index.html 是 index.template.html 的
 * 产物，两者必须同步（改模板后须重跑 prepare-home.mjs）。
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const homeDir = join(process.cwd(), "public", "home");
const read = (name: string): string => readFileSync(join(homeDir, name), "utf8");

const PAGES = ["index.template.html", "products.html", "index.html"] as const;

describe.each(PAGES)("官网 %s：APK 下载只走本站", (page) => {
  const html = read(page);

  it("下载按钮初始 href 是站内直链，不是 GitHub 仓库页", () => {
    const m = html.match(/id="flard-download"[\s\S]*?href="([^"]+)"/);
    expect(m).not.toBeNull();
    expect(m![1]).toBe("/api/v1/site/apk-download");
  });

  it("不残留 GitHub 回退逻辑与外链", () => {
    expect(html).not.toContain("fromGithub");
    expect(html).not.toContain("RAW_ROOT");
    expect(html).not.toContain("REPO_PAGE");
    expect(html).not.toContain("github.com/liuhan49");
    expect(html).not.toContain("raw.githubusercontent.com");
    expect(html).not.toContain("前往下载页");
    expect(html).not.toContain("前往仓库下载页");
  });

  it("失败态保持站内直链并提示准备中", () => {
    expect(html).toContain("重试下载");
    expect(html).toContain("安装包正在准备中，请稍后重试");
    // fail() 内仍指向站内下载端点。
    expect(html).toMatch(/function fail\(\)[\s\S]*?SITE_APK/);
  });
});

describe("产物与模板同步", () => {
  it("index.html 与模板的下载脚本一致（仅占位符差异）", () => {
    const tpl = read("index.template.html");
    const out = read("index.html");
    const grab = (s: string): string => {
      const i = s.indexOf("Flard 最新版 APK");
      expect(i).toBeGreaterThan(-1);
      return s.slice(i, s.indexOf("</script>", i));
    };
    expect(grab(out)).toBe(grab(tpl));
  });
});