/**
 * 每个场景可用的辅助层（v4.0.0），与 backend/app/services/pbl/sim/layers.py 同一份表。
 * 辅助层只改画面，不改指标。
 */
export const LAYERS: Record<string, Record<string, string>> = {
  gimbal_pid: { error_arrow: "误差箭头", pid_terms: "P/I/D 三项输出", saturation: "输出饱和" },
  flywheel: { energy_loss: "每发带走的速度", integral_bar: "误差积分条" },
  ballistics: { velocity_triangle: "速度分解", drag_vector: "空气阻力方向", vacuum_path: "真空弹道对照" },
  armor_ranging: { light_path: "小孔成像光路", similar_triangles: "相似三角形" },
  predict_shot: { lead: "提前量箭头", filter_compare: "滤波前后对比" },
  mecanum: { roller_forces: "辊子受力方向" },
  power_limit: { power_area: "超功率面积", buffer_tank: "缓冲能量水箱" },
  spin_top: { angle_sum: "角度相加关系" },
};

export function layerLabel(model: string, id: string): string {
  return LAYERS[model]?.[id] ?? id;
}
