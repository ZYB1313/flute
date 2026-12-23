/** 英文标记的中文展示映射（v1.8 §5.3）；由 feynman-board.spec 拆出，断言未改。 */
import { describe, expect, it } from "vitest";

import {
  DIFFICULTY_ZH,
  LEVEL_ZH,
  STATUS_ZH,
  zhDifficulty,
  zhLevel,
  zhStatus,
} from "@/utils/zhLabels";

describe("zhLabels：§5.3 展示层中文映射（后端枚举不动）", () => {
  it("level 四映射钉死，未知值原样返回", () => {
    expect(LEVEL_ZH).toEqual({
      weak: "薄弱",
      fair: "半掌握",
      good: "良好",
      mastered: "已掌握",
    });
    expect(zhLevel("weak")).toBe("薄弱");
    expect(zhLevel("fair")).toBe("半掌握");
    expect(zhLevel("good")).toBe("良好");
    expect(zhLevel("mastered")).toBe("已掌握");
    // 存量中文旧值/未知值不得被改写或吞掉。
    expect(zhLevel("熟悉")).toBe("熟悉");
    expect(zhLevel("unknown")).toBe("unknown");
  });

  it("status 四映射钉死，未知值原样返回", () => {
    expect(STATUS_ZH).toEqual({
      passed: "已通过",
      weak: "薄弱",
      half: "半掌握",
      mastered: "已掌握",
    });
    expect(zhStatus("passed")).toBe("已通过");
    expect(zhStatus("weak")).toBe("薄弱");
    expect(zhStatus("half")).toBe("半掌握");
    expect(zhStatus("mastered")).toBe("已掌握");
    expect(zhStatus("其他")).toBe("其他");
  });

  it("difficulty 三映射钉死，未知值原样返回", () => {
    expect(DIFFICULTY_ZH).toEqual({ easy: "基础", medium: "进阶", hard: "挑战" });
    expect(zhDifficulty("easy")).toBe("基础");
    expect(zhDifficulty("medium")).toBe("进阶");
    expect(zhDifficulty("hard")).toBe("挑战");
    expect(zhDifficulty("expert")).toBe("expert");
  });
});
