/**
 * PBL 管理后台 API 接线：钉住每个方法的 HTTP 动词、路径与 payload，
 * 防止页面看起来能点、实际打到不存在的端点上。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const client = vi.hoisted(() => ({
  adminGet: vi.fn(),
  adminPost: vi.fn(),
  adminPut: vi.fn(),
  adminDelete: vi.fn(),
}));
vi.mock("@/api/adminClient", () => client);

import * as api from "@/api/adminPbl";

const pack = { code: "demo", title: "示例" } as api.PblMicroPack;
const spec = {
  code: "source-a",
  kind: "contest",
  title: "来源",
  url: "https://example.org/source",
  license_spdx: "FACTS-ONLY",
  license_tier: "T2",
  attribution: "示例出处",
  notes: "",
  fetch_spec: {},
} as api.PblSourceSpec;

beforeEach(() => {
  vi.clearAllMocks();
  for (const method of Object.values(client)) method.mockResolvedValue({});
});

describe("adminPbl API 契约", () => {
  it("元数据、看板与列表查询走 GET，空查询不传多余参数", async () => {
    await api.getPblMeta();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/meta");
    await api.getPblStats(7);
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/stats", { days: 7 });
    await api.listPblMicros({ status: "pending", q: "贝叶斯", page: 2, size: 12 });
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/micros", {
      status: "pending",
      q: "贝叶斯",
      page: 2,
      size: 12,
    });
    await api.exportPblPack();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/export", undefined);
    await api.exportPblPack(["risk-flag", "trend-decay"]);
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/export", {
      codes: "risk-flag,trend-decay",
    });
  });

  it("微项目校验、新建、更新、删除与批量审核的动词和路径", async () => {
    await api.validatePblMicro(pack);
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/validate", { pack });
    await api.createPblMicro(pack);
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/micros", { pack });
    await api.updatePblMicro("m/1", pack);
    expect(client.adminPut).toHaveBeenLastCalledWith("/admin/pbl/micros/m%2F1", { pack });
    await api.getPblMicro("m/1");
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/micros/m%2F1");
    await api.deletePblMicro("m/1");
    expect(client.adminDelete).toHaveBeenLastCalledWith("/admin/pbl/micros/m%2F1");
    const body = { ids: ["m1"], action: "reject" as const, note: "请补提示" };
    await api.reviewPblMicros(body);
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/micros/review", body);
  });

  it("导入先干跑、模板、起步包与 AI 草稿", async () => {
    await api.importPblPack({ payload: { micros: [pack] }, dry_run: true, update: false });
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/import", {
      payload: { micros: [pack] },
      dry_run: true,
      update: false,
    });
    await api.installPblStarter();
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/starter-pack");
    await api.installPblStarter("robotics");
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/starter-pack?pack=robotics");
    await api.getPblTemplate();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/template");
    const draftBody = { brief: "一个真实问题的摘要".repeat(4), count: 2, source_code: "s1" };
    await api.generatePblDrafts(draftBody);
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/drafts", draftBody);
    await api.generatePblDrafts({ ...draftBody, domain: "engineering" });
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/drafts", { ...draftBody, domain: "engineering" });
    await api.listPblSimModels();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/sim-models");
  });

  it("内容源 CRUD 与审核", async () => {
    await api.listPblSources();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/sources");
    await api.createPblSource(spec);
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/sources", { spec });
    await api.updatePblSource("s/1", spec);
    expect(client.adminPut).toHaveBeenLastCalledWith("/admin/pbl/sources/s%2F1", { spec });
    await api.reviewPblSource("s/1", { action: "approve" });
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/sources/s%2F1/review", {
      action: "approve",
    });
    await api.deletePblSource("s/1");
    expect(client.adminDelete).toHaveBeenLastCalledWith("/admin/pbl/sources/s%2F1");
  });

  it("路径、提示词版本与投诉状态机", async () => {
    const path = {
      code: "path-a",
      title: "路径",
      intro: "",
      items: ["a", "b"],
      ordinal: 1,
      published: false,
    } as api.PblPathSpec;
    await api.listPblPaths();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/paths");
    await api.savePblPath(path);
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/paths", { spec: path });
    await api.deletePblPath("p/1");
    expect(client.adminDelete).toHaveBeenLastCalledWith("/admin/pbl/paths/p%2F1");

    await api.listPblPrompts();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/prompts");
    await api.listPblPrompts("engineering");
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/prompts?domain=engineering");
    await api.addPblPrompt("pbl_coach_modeling", {
      version: "1.1.0",
      content: "新的建模教练提示词，至少二十个字。",
      activate: true,
    });
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/prompts/pbl_coach_modeling", {
      version: "1.1.0",
      content: "新的建模教练提示词，至少二十个字。",
      activate: true,
    });
    await api.activatePblPrompt("pbl_coach_modeling", "1.0.0");
    expect(client.adminPost).toHaveBeenLastCalledWith(
      "/admin/pbl/prompts/pbl_coach_modeling/activate",
      { version: "1.0.0" },
    );

    await api.listPblTakedowns();
    expect(client.adminGet).toHaveBeenLastCalledWith("/admin/pbl/takedowns");
    await api.movePblTakedown("t/1", { status: "suspended", note: "先下架" });
    expect(client.adminPost).toHaveBeenLastCalledWith("/admin/pbl/takedowns/t%2F1", {
      status: "suspended",
      note: "先下架",
    });
  });
});
