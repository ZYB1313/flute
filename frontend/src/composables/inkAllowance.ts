/**
 * v4.6.0 手写识别含在题价里：每道题前几次识别不另扣，超出才按次收.
 *
 * 作答面板打开一道题时记下它的 attempt_id，手写识别请求带上它，后端据此判断还剩几次赠送；
 * 识别结果里的 included_left 回写到这里，手写板的说明文字跟着变。
 * 不带题目（比如笔记里的手写）时照旧按次收。
 */
import { ref } from "vue";

/** 当前正在做的那道题；没有为 null。 */
export const inkAttemptId = ref<string | null>(null);
/** 这道题还剩几次赠送；不知道为 null。 */
export const inkIncludedLeft = ref<number | null>(null);

export function setInkAttempt(id: string | null, includedLeft: number | null = null): void {
  inkAttemptId.value = id;
  inkIncludedLeft.value = id ? includedLeft : null;
}
