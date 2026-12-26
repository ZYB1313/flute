"""Auxiliary drawing layers per scene (v4.0.0).

辅助层只改画面、不改指标：分镜动画（``explain``）的每一帧、实验台的「辅助线」开关都只能
引用这里登记过的层。前端 ``frontend/src/sim/layers.ts`` 是同一份表（vitest 核对两边一致）。
"""

from __future__ import annotations

from typing import Final

__all__ = ["LAYERS", "layers_text"]

#: 模型 id → {层 id: 中文名}。公式模型（formula）没有辅助层。
LAYERS: Final[dict[str, dict[str, str]]] = {
    "gimbal_pid": {
        "error_arrow": "误差箭头",
        "pid_terms": "P/I/D 三项输出",
        "saturation": "输出饱和",
    },
    "flywheel": {"energy_loss": "每发带走的速度", "integral_bar": "误差积分条"},
    "ballistics": {
        "velocity_triangle": "速度分解",
        "drag_vector": "空气阻力方向",
        "vacuum_path": "真空弹道对照",
    },
    "armor_ranging": {"light_path": "小孔成像光路", "similar_triangles": "相似三角形"},
    "predict_shot": {"lead": "提前量箭头", "filter_compare": "滤波前后对比"},
    "mecanum": {"roller_forces": "辊子受力方向"},
    "power_limit": {"power_area": "超功率面积", "buffer_tank": "缓冲能量水箱"},
    "spin_top": {"angle_sum": "角度相加关系"},
}


def layers_text() -> str:
    """The catalogue as compact text, for authoring prompts."""
    return "\n".join(
        f"- {model}：" + "；".join(f"{k}={v}" for k, v in table.items())
        for model, table in LAYERS.items()
    )
