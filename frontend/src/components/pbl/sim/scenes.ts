/**
 * 互动实验的画面登记表：模型 id → 场景组件 + 回放时长。
 *
 * 场景组件的约定：props `{ values, result, playhead, editable, goals, tunable }`，
 * 事件 `set(id, value)`（在画面上直接拖动时）与 `commit()`（拖完，记一组实验）。
 */
import type { Component } from "vue";

import type { SimResult, SimValues } from "@/sim";
import type { FlywheelTrace, SpinTrace, StepTrace } from "@/sim/models/control";
import type { PredictTrace } from "@/sim/models/aiming";

import BallisticsScene from "./BallisticsScene.vue";
import FlywheelScene from "./FlywheelScene.vue";
import GimbalScene from "./GimbalScene.vue";
import MecanumScene from "./MecanumScene.vue";
import PowerScene from "./PowerScene.vue";
import PredictScene from "./PredictScene.vue";
import RangingScene from "./RangingScene.vue";
import SpinScene from "./SpinScene.vue";

export interface SceneEntry {
  component: Component;
  /** 回放一次用多少秒（真实时间太短的过程会放慢）。 */
  seconds: (result: SimResult<unknown>, values: SimValues) => number;
}

export const SCENES: Record<string, SceneEntry> = {
  gimbal_pid: {
    component: GimbalScene,
    seconds: (r) => (r.trace as StepTrace).duration * 2.5,
  },
  flywheel: {
    component: FlywheelScene,
    seconds: (r) => (r.trace as FlywheelTrace).end * 3,
  },
  ballistics: {
    component: BallisticsScene,
    seconds: (r) => Math.max(0.2, r.metrics.flight_s) * 8,
  },
  armor_ranging: {
    component: RangingScene,
    seconds: () => 1.2,
  },
  predict_shot: {
    component: PredictScene,
    seconds: (r) => {
      const t = (r.trace as PredictTrace).t;
      return t[t.length - 1] ?? 5;
    },
  },
  mecanum: {
    component: MecanumScene,
    seconds: (_r, v) => v.duration * 1.5,
  },
  power_limit: {
    component: PowerScene,
    seconds: (r) => r.metrics.time_s * 2,
  },
  spin_top: {
    component: SpinScene,
    seconds: (r) => {
      const t = (r.trace as SpinTrace).t;
      return (t[t.length - 1] ?? 2) * 2;
    },
  },
};
