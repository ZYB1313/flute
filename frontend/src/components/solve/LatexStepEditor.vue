<script setup lang="ts">
/**
 * 一步作答的公式编辑器（V2.0.0 大题刷题 / 改错台阶三共用）。
 *
 * 取舍说明（假设清单）：mathlive 暂缓引入 —— 用 LaTeX textarea + 实时 KaTeX
 * 预览 + 符号面板 + 「/」分数快捷达到同等可用性，零新增依赖。KaTeX 走项目
 * 既有本地字体（main.ts 已引 katex.min.css），绝不引 CDN（V-F4）。
 *
 * 渲染安全：预览用 katex.renderToString（throwOnError:false, trust:false），
 * 与 useMarkdown 同口径；写错的公式就地显示红色源码，不抛异常不白屏。
 */
import { renderTex } from "@/composables/tex";
import { computed, nextTick, ref, toRef, watch } from "vue";

import InkPad from "@/components/solve/InkPad.vue";
import TapFormulaEditor from "@/components/solve/TapFormulaEditor.vue";
import type { SolveVerdict } from "@/api/solve";
import { formulaLines } from "@/composables/formulaLines";
import { parseFormulaTree } from "@/composables/formulaTree";
import { hasTouchInput } from "@/composables/useTouchDevice";
import FormulaSuggest from "@/components/solve/FormulaSuggest.vue";
import { extractFormulaSegments, useFormulaParse, type FormulaSegment } from "@/composables/useFormulaParse";
import { wrapBareCjkForLatex } from "@/composables/formulaLang";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    placeholder?: string;
    disabled?: boolean;
    /** 紧凑模式（改错台阶三的行内编辑）。 */
    compact?: boolean;
    /** 没有触屏的电脑也给手写入口（鼠标或数位板书写）；默认只在触屏设备显示。 */
    desktopInk?: boolean;
    /** 合并模式：一个卡片，控件用得上才出现（见 StepComposer）。 */
    tidy?: boolean;
    /** 已有结论：合并模式下只展示式子。 */
    settled?: boolean;
    /** 合并模式下写了多个式子时，每一行的判定。 */
    lineVerdicts?: SolveVerdict[];
  }>(),
  { placeholder: "输入这一步的 LaTeX 表达式…", disabled: false, compact: false, desktopInk: false, tidy: false, settled: false, lineVerdicts: () => [] },
);

const emit = defineEmits<{
  (e: "update:modelValue", value: string): void;
}>();

const textarea = ref<HTMLTextAreaElement | null>(null);

/** 符号面板：常用符号一键插入到光标处。 */
const SYMBOLS: { label: string; insert: string }[] = [
  { label: "分数", insert: "\\frac{}{}" },
  { label: "根号", insert: "\\sqrt{}" },
  { label: "上标", insert: "^{}" },
  { label: "下标", insert: "_{}" },
  { label: "±", insert: "\\pm " },
  { label: "×", insert: "\\times " },
  { label: "÷", insert: "\\div " },
  { label: "≤", insert: "\\leq " },
  { label: "≥", insert: "\\geq " },
  { label: "≠", insert: "\\neq " },
  { label: "≈", insert: "\\approx " },
  { label: "∞", insert: "\\infty " },
  { label: "π", insert: "\\pi " },
  { label: "θ", insert: "\\theta " },
  { label: "α", insert: "\\alpha " },
  { label: "β", insert: "\\beta " },
  { label: "Δ", insert: "\\Delta " },
  { label: "∑", insert: "\\sum_{}^{}" },
  { label: "∫", insert: "\\int_{}^{}" },
  { label: "lim", insert: "\\lim_{ \\to }" },
  { label: "sin", insert: "\\sin " },
  { label: "cos", insert: "\\cos " },
  { label: "tan", insert: "\\tan " },
  { label: "ln", insert: "\\ln " },
  { label: "log", insert: "\\log_{}" },
  { label: "→", insert: "\\to " },
];

/** V2.1.1 集合符号组。 */
const SET_SYMBOLS: { label: string; insert: string }[] = [
  { label: "∪", insert: "\\cup " },
  { label: "∩", insert: "\\cap " },
  { label: "⊆", insert: "\\subseteq " },
  { label: "⊂", insert: "\\subset " },
  { label: "∅", insert: "\\emptyset " },
  { label: "∈", insert: "\\in " },
  { label: "∉", insert: "\\notin " },
  { label: "∀", insert: "\\forall " },
  { label: "∃", insert: "\\exists " },
];

/** V2.1.1 逻辑符号组。 */
const LOGIC_SYMBOLS: { label: string; insert: string }[] = [
  { label: "∵", insert: "\\because " },
  { label: "∴", insert: "\\therefore " },
  { label: "⇒", insert: "\\Rightarrow " },
  { label: "⇔", insert: "\\Leftrightarrow " },
];

/** V2.1.1 导数符号组。 */
const DERIV_SYMBOLS: { label: string; insert: string }[] = [
  { label: "′", insert: "^{\\prime}" },
  { label: "d/dx", insert: "\\frac{\\mathrm{d}}{\\mathrm{d}x}" },
  { label: "∂", insert: "\\partial " },
];

/** V2.1.1 区间骨架组（半开/闭区间一键插入）。 */
const INTERVAL_SYMBOLS: { label: string; insert: string }[] = [
  { label: "[a,b)", insert: "\\left[a, b\\right)" },
  { label: "[a,b]", insert: "\\left[a, b\\right]" },
  { label: "(a,b)", insert: "\\left(a, b\\right)" },
];

/** V2.1.1 希腊字母面板：全 24 小写 + 常用大写。 */
const GREEK_SYMBOLS: { label: string; insert: string }[] = [
  { label: "α", insert: "\\alpha " },
  { label: "β", insert: "\\beta " },
  { label: "γ", insert: "\\gamma " },
  { label: "δ", insert: "\\delta " },
  { label: "ε", insert: "\\varepsilon " },
  { label: "ζ", insert: "\\zeta " },
  { label: "η", insert: "\\eta " },
  { label: "θ", insert: "\\theta " },
  { label: "ι", insert: "\\iota " },
  { label: "κ", insert: "\\kappa " },
  { label: "λ", insert: "\\lambda " },
  { label: "μ", insert: "\\mu " },
  { label: "ν", insert: "\\nu " },
  { label: "ξ", insert: "\\xi " },
  { label: "ο", insert: "o " },
  { label: "π", insert: "\\pi " },
  { label: "ρ", insert: "\\rho " },
  { label: "σ", insert: "\\sigma " },
  { label: "τ", insert: "\\tau " },
  { label: "υ", insert: "\\upsilon " },
  { label: "φ", insert: "\\varphi " },
  { label: "χ", insert: "\\chi " },
  { label: "ψ", insert: "\\psi " },
  { label: "ω", insert: "\\omega " },
  { label: "Γ", insert: "\\Gamma " },
  { label: "Δ", insert: "\\Delta " },
  { label: "Θ", insert: "\\Theta " },
  { label: "Λ", insert: "\\Lambda " },
  { label: "Ξ", insert: "\\Xi " },
  { label: "Π", insert: "\\Pi " },
  { label: "Σ", insert: "\\Sigma " },
  { label: "Υ", insert: "\\Upsilon " },
  { label: "Φ", insert: "\\Phi " },
  { label: "Ψ", insert: "\\Psi " },
  { label: "Ω", insert: "\\Omega " },
];

/** V2.1.1 化学单质按钮：常见元素符号与双原子气体。 */
const CHEM_ELEMENTS: { label: string; insert: string }[] = [
  { label: "S", insert: "S" },
  { label: "Fe", insert: "Fe" },
  { label: "Cu", insert: "Cu" },
  { label: "C", insert: "C" },
  { label: "P", insert: "P" },
  { label: "Na", insert: "Na" },
  { label: "Mg", insert: "Mg" },
  { label: "Al", insert: "Al" },
  { label: "Si", insert: "Si" },
  { label: "O₂", insert: "O_{2}" },
  { label: "H₂", insert: "H_{2}" },
  { label: "N₂", insert: "N_{2}" },
  { label: "Cl₂", insert: "Cl_{2}" },
];

/** 化学快捷入口：%、气体/沉淀箭头、反应箭头与常见条件。 */
const CHEM_SYMBOLS: { label: string; insert: string }[] = [
  { label: "%", insert: "\\%" },
  { label: "↑", insert: "\\uparrow " },
  { label: "↓", insert: "\\downarrow " },
  { label: "反应→", insert: "\\longrightarrow " },
  { label: "可逆⇌", insert: "\\rightleftharpoons " },
  { label: "点燃", insert: "\\xrightarrow{\\text{点燃}}" },
  { label: "加热", insert: "\\xrightarrow{\\triangle}" },
  { label: "催化剂", insert: "\\xrightarrow{\\text{催化剂}}" },
];

const panelOpen = ref(false);

// ---- V2.1.1 撤销/恢复：onInput/insertAtCursor/pickCandidate 记快照 ----------
// 快照栈存「改动前」的整串值；恢复栈存被撤销的值。上限 64 防内存膨胀。
const undoStack = ref<string[]>([]);
const redoStack = ref<string[]>([]);
const canUndo = computed(() => undoStack.value.length > 0);
const canRedo = computed(() => redoStack.value.length > 0);

/** 改动前记快照（值没变不记，避免空快照占位）。 */
function pushHistory(prev: string, next: string): void {
  if (prev === next) return;
  undoStack.value = [...undoStack.value.slice(-63), prev];
  redoStack.value = [];
}

function undo(): void {
  const prev = undoStack.value.at(-1);
  if (prev === undefined || props.disabled) return;
  undoStack.value = undoStack.value.slice(0, -1);
  redoStack.value = [...redoStack.value, props.modelValue];
  insertedModules.value = [];
  fracSkeleton.value = null;
  emit("update:modelValue", prev);
}

function redo(): void {
  const next = redoStack.value.at(-1);
  if (next === undefined || props.disabled) return;
  redoStack.value = redoStack.value.slice(0, -1);
  undoStack.value = [...undoStack.value, props.modelValue];
  insertedModules.value = [];
  fracSkeleton.value = null;
  emit("update:modelValue", next);
}

/** 手写板入口：触屏设备始终有，电脑端由页面决定（大题陪写开启）。 */
const canInk = props.desktopInk || hasTouchInput();
const inking = ref(false);

/** 手写结果插到光标处（空框即整行）。 */
function onInk(tex: string): void {
  // 一次手写了几个式子：一行一个，另起一行接在已有内容后面。
  if (tex.includes("\n")) replaceAll([props.modelValue.trim(), tex].filter(Boolean).join("\n"));
  else insertAtCursor(tex);
  // 填进来的式子继续可以点哪改哪。
  tapping.value = true;
  // 等父组件写回新值后再收起口述候选。
  void nextTick(() => {
    dismissed.value = props.modelValue;
  });
}

/** V3.5.0 预览区可切换成「点哪改哪」；紧凑模式由外层自己提供点选编辑。 */
const tapping = ref(false);
const tappable = computed(
  () =>
    !props.compact &&
    !props.disabled &&
    // 合并模式下框里可能是中文动作，那不是一个可以点选的式子。
    !(props.tidy && /[㐀-鿿]/.test(props.modelValue)) &&
    parseFormulaTree(props.modelValue) !== null,
);
/** 合并模式下一行一个式子，逐个显示、逐个判定。 */
const lines = computed(() => (props.tidy ? formulaLines(props.modelValue) : [props.modelValue]));
const LINE_MARK: Record<SolveVerdict, string> = {
  correct: "✓ 正确", incorrect: "✗ 有错", uncertain: "待确认", skipped: "",
};

function editLine(i: number, parts: string[]): void {
  onTapEdit(lines.value.flatMap((line, k) => (k === i ? parts : [line])).join("\n"));
}

const showTap = computed(() => tappable.value && (props.tidy || tapping.value));
const showPreview = computed(() =>
  props.tidy
    ? !showTap.value && props.modelValue.trim() !== "" && (props.settled || !/[㐀-鿿]/.test(props.modelValue))
    : !showTap.value,
);

/** 供外层整体替换内容（代笔结果），照常可以撤销。 */
function replaceAll(tex: string): void {
  onTapEdit(tex);
}
defineExpose({ replaceAll, openInk: () => (inking.value = true) });

/** 点选编辑的改动照常进撤销栈，并收起口述候选。 */
function onTapEdit(next: string): void {
  pushHistory(props.modelValue, next);
  insertedModules.value = [];
  dismissed.value = next;
  emit("update:modelValue", next);
}

/** 实时预览 HTML（空输入给占位提示）。 */
const previewHtml = computed(() => {
  const tex = props.modelValue.trim();
  if (!tex) return "";
  const render = (src: string): string =>
    renderTex(src, {
      displayMode: true,
      throwOnError: false,
      output: "html",
      strict: false,
      trust: false,
    });
  try {
    let html = render(tex);
    // V2.0.6 混写兜底：KaTeX 报红且含中文 → 裸中文包 \text{…} 重渲。
    if (html.includes("katex-error") && /[㐀-鿿]/.test(tex)) {
      const wrapped = wrapBareCjkForLatex(tex);
      if (wrapped && wrapped !== tex) html = render(wrapped);
    }
    // 仍报错 → 中性原文展示（不红色吓人、不抛异常）。
    if (html.includes("katex-error")) {
      return `<code class="solve-editor__fallback">${tex
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")}</code>`;
    }
    return html;
  } catch {
    return `<code class="solve-editor__fallback">${tex
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")}</code>`;
  }
});

function onInput(event: Event): void {
  // 手动键入改动文本后，符号模块登记作废（退格回到逐字删除）。
  insertedModules.value = [];
  // V2.1.3 学生继续输入 → 重新拉出候选（收起只针对落定的那一版文本）。
  dismissed.value = null;
  const next = (event.target as HTMLTextAreaElement).value;
  pushHistory(props.modelValue, next);
  emit("update:modelValue", next);
}

/** 在光标处插入文本；无焦点信息时追加到末尾。 */
function insertAtCursor(text: string): void {
  const el = textarea.value;
  const value = props.modelValue;
  if (!el) {
    pushHistory(value, value + text);
    emit("update:modelValue", value + text);
    return;
  }
  const start = el.selectionStart ?? value.length;
  const end = el.selectionEnd ?? value.length;
  const next = value.slice(0, start) + text + value.slice(end);
  pushHistory(value, next);
  emit("update:modelValue", next);
  // V2.0.6 登记刚插入的符号模块（退格整块删除用）；只保留最近 16 个。
  insertedModules.value = [
    ...insertedModules.value.slice(-15),
    { text, start, end: start + text.length, value: next },
  ];
  // 模板有空位就把光标放进第一个空位，否则落在插入文本之后。
  const blank = text.search(/\{\}/);
  requestAnimationFrame(() => {
    el.focus();
    const pos = start + (blank >= 0 ? blank + 1 : text.length);
    el.setSelectionRange(pos, pos);
  });
}

function insertSymbol(insert: string): void {
  insertAtCursor(insert);
  panelOpen.value = false;
}

// ---- V2.0.1 口述公式候选（纯本地解析，debounce≤120ms） ----------------------
const { candidates: wholeCandidates } = useFormulaParse(toRef(props, "modelValue"));
const suggestIndex = ref(-1);

// ---- V2.0.5 长文本分段高亮：提取可转写段，点击切换候选 ----------------------
const segments = ref<FormulaSegment[]>([]);
const activeSeg = ref(-1);
let segTimer: ReturnType<typeof setTimeout> | null = null;

watch(
  () => props.modelValue,
  (v) => {
    if (segTimer !== null) clearTimeout(segTimer);
    segTimer = setTimeout(() => {
      segTimer = null;
      try {
        segments.value = extractFormulaSegments(v);
      } catch {
        segments.value = [];
      }
      if (activeSeg.value >= segments.value.length) activeSeg.value = -1;
    }, 120);
  },
  { immediate: true },
);

/**
 * 高亮块行：多段必显；单段若是整句的一部分也显。
 * 单段恰好就是整串时，仅当它的候选与整串候选不同才显（避免重复行）。
 */
const showSegRow = computed(() => {
  const list = segments.value;
  if (list.length === 0) return false;
  if (list.length > 1) return true;
  const only = list[0]!;
  if (only.text.trim() !== props.modelValue.trim()) return true;
  return JSON.stringify(only.candidates) !== JSON.stringify(wholeCandidates.value);
});

/** 候选框数据源：选中高亮块 → 该段候选；否则整串候选（既有行为）。 */
const candidates = computed(() =>
  activeSeg.value >= 0 ? (segments.value[activeSeg.value]?.candidates ?? []) : wholeCandidates.value,
);

// ---- V2.1.3 转写完成后收起候选（需求四） ----------------------------------
// dismissed 记录「已处理完毕的文本」：点选候选后整串/该段落定，浮层立即
// 收起；只有学生再次手动改动文本才重新拉出。Escape 同样收起当前文本。
const dismissed = ref<string | null>(null);
const visibleCandidates = computed(() =>
  dismissed.value === props.modelValue ? [] : candidates.value,
);

function pickSegment(i: number): void {
  activeSeg.value = activeSeg.value === i ? -1 : i;
  suggestIndex.value = -1;
  // 重新选段是显式要看候选的动作，解除收起。
  dismissed.value = null;
}

/**
 * 点选/回车选中候选：
 * * 选中了高亮块 → 只替换该段原文（其余推理文字保留）；
 * * 未选中 → 整体替换输入（口述串 → LaTeX，V2.0.1 契约不变）。
 */
function pickCandidate(tex: string): void {
  const seg = activeSeg.value >= 0 ? segments.value[activeSeg.value] : undefined;
  if (seg && props.modelValue.slice(seg.start, seg.end) === seg.text) {
    const next = props.modelValue.slice(0, seg.start) + tex + props.modelValue.slice(seg.end);
    pushHistory(props.modelValue, next);
    emit("update:modelValue", next);
    activeSeg.value = -1;
    suggestIndex.value = -1;
    // V2.1.3 该段已转写落定：收起浮层，直到学生再次手动改动。
    dismissed.value = next;
    const el = textarea.value;
    requestAnimationFrame(() => {
      el?.focus();
      const pos = seg.start + tex.length;
      el?.setSelectionRange(pos, pos);
    });
    return;
  }
  pushHistory(props.modelValue, tex);
  emit("update:modelValue", tex);
  suggestIndex.value = -1;
  // V2.1.3 整串已转写落定：收起浮层（成熟 LaTeX 的单候选也不残留）。
  dismissed.value = tex;
  const el = textarea.value;
  requestAnimationFrame(() => {
    el?.focus();
    const pos = tex.length;
    el?.setSelectionRange(pos, pos);
  });
}

/**
 * 「/」快捷分数：在光标处把前一个「项」包进 \frac{}{}。
 * 项的取法：光标前连续的字母数字/括号块；取不到就放空的分子位。
 * 候选框开着时 ↑↓/Enter/Escape 优先走候选选择。
 *
 * 后悔药：刚插入的骨架分母还空着时按回车（无候选选中）→ 完整删除骨架、
 * 恢复插入前的原文本与光标，而不是把半成品 \frac 提交成渲染错误。
 */
interface FracSkeleton {
  before: string;
  next: string;
  cursor: number;
  tailLen: number;
}
const fracSkeleton = ref<FracSkeleton | null>(null);

/**
 * V2.0.6 符号模块原子删除：符号面板插入的整串（\frac{}{}、\xrightarrow{…}…）
 * 在紧随其后按退格时整块删掉，而不是一个字符一个字符删出语法错误。
 * 只认「插入后原文未再改动」的模块；学生编辑过内部就走普通逐字删除。
 */
interface InsertedModule {
  text: string;
  start: number;
  end: number;
  value: string;
}
const insertedModules = ref<InsertedModule[]>([]);

/**
 * 「/」前面的那一项：整组括号、带上下标的字母都算一项（(x+1)、x^2、f(x)）。
 * 单独的一组括号做分子时去掉括号——分数线本身就起括号的作用。
 */
function trailingTerm(before: string): { raw: string; tex: string } {
  if (before.endsWith(")")) {
    let depth = 0;
    for (let i = before.length - 1; i >= 0; i -= 1) {
      if (before[i] === ")") depth += 1;
      else if (before[i] === "(" && --depth === 0) {
        const name = /\\?[A-Za-z0-9]+$/.exec(before.slice(0, i))?.[0] ?? "";
        if (/\\left$/.test(name)) break;
        const raw = name + before.slice(i);
        return { raw, tex: name ? raw : raw.slice(1, -1) };
      }
    }
    return { raw: "", tex: "" };
  }
  const raw =
    /(?:\\?[A-Za-z0-9.](?:\{[^{}]*\})?(?:[\^_](?:\{[^{}]*\}|[A-Za-z0-9]))*)+$/.exec(before)?.[0] ?? "";
  return { raw, tex: raw };
}

function onKeydown(event: KeyboardEvent): void {
  if (props.disabled) return;
  // V2.1.1 撤销/恢复：ctrl+z / ctrl+y（ctrl+shift+z 同恢复），与按钮同效。
  if ((event.ctrlKey || event.metaKey) && !event.altKey) {
    const key = event.key.toLowerCase();
    if (key === "z" && !event.shiftKey) {
      event.preventDefault();
      undo();
      return;
    }
    if (key === "y" || (key === "z" && event.shiftKey)) {
      event.preventDefault();
      redo();
      return;
    }
  }
  if (visibleCandidates.value.length > 0) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      suggestIndex.value = (suggestIndex.value + 1) % visibleCandidates.value.length;
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      suggestIndex.value =
        suggestIndex.value <= 0 ? visibleCandidates.value.length - 1 : suggestIndex.value - 1;
      return;
    }
    if (event.key === "Enter" && suggestIndex.value >= 0 && !event.isComposing) {
      event.preventDefault();
      const tex = visibleCandidates.value[suggestIndex.value];
      if (tex) pickCandidate(tex);
      return;
    }
    if (event.key === "Escape") {
      // V2.1.3 Escape 收起整个浮层（不只是清键盘高亮）。
      suggestIndex.value = -1;
      dismissed.value = props.modelValue;
      return;
    }
  }
  // 空分母骨架 + 回车（无候选选中）：整体撤销刚插入的 \frac，恢复原文本。
  if (event.key === "Enter" && !event.isComposing && fracSkeleton.value) {
    const sk = fracSkeleton.value;
    const el = textarea.value;
    const pos = el?.selectionStart ?? props.modelValue.length;
    if (props.modelValue === sk.next && pos === sk.cursor) {
      event.preventDefault();
      fracSkeleton.value = null;
      emit("update:modelValue", sk.before);
      requestAnimationFrame(() => {
        el?.focus();
        const back = sk.before.length - sk.tailLen;
        el?.setSelectionRange(back, back);
      });
      return;
    }
    fracSkeleton.value = null;
  }
  // V2.0.6 退格整块删除符号模块（光标紧随模块末尾且原文未再改动）。
  if (event.key === "Backspace" && !event.isComposing) {
    const el = textarea.value;
    const value = props.modelValue;
    const pos = el?.selectionStart ?? value.length;
    const end = el?.selectionEnd ?? pos;
    if (el && pos === end) {
      const hit = insertedModules.value.find(
        (m) => m.value === value && m.end === pos && value.slice(m.start, m.end) === m.text,
      );
      if (hit) {
        event.preventDefault();
        insertedModules.value = insertedModules.value.filter((m) => m !== hit);
        emit("update:modelValue", value.slice(0, hit.start) + value.slice(hit.end));
        requestAnimationFrame(() => {
          el.focus();
          el.setSelectionRange(hit.start, hit.start);
        });
        return;
      }
    }
    // 普通退格会改动文本：所有已登记模块作废，避免误删学生编辑过的内容。
    insertedModules.value = [];
  }
  if (event.key !== "/" || event.isComposing) return;
  const el = textarea.value;
  if (!el) return;
  event.preventDefault();
  const value = props.modelValue;
  const pos = el.selectionStart ?? value.length;
  const before = value.slice(0, pos);
  const { raw, tex: numerator } = trailingTerm(before);
  const head = before.slice(0, before.length - raw.length);
  const tail = value.slice(el.selectionEnd ?? pos);
  // 分母括号立即闭合：半成品也是合法 LaTeX；光标后的内容留在分数外面。
  const next = `${head}\\frac{${numerator}}{}${tail}`;
  const cursor = head.length + `\\frac{${numerator}}{`.length;
  fracSkeleton.value = { before: value, next, cursor, tailLen: tail.length };
  pushHistory(value, next);
  emit("update:modelValue", next);
  requestAnimationFrame(() => {
    el.focus();
    // 光标落在分母位，学生接着写分母。
    el.setSelectionRange(cursor, cursor);
  });
}
</script>

<template>
  <div class="solve-editor" :class="{ 'solve-editor--compact': compact, 'solve-editor--tidy': tidy }">
    <!-- V2.0.5 可转写段高亮块：点击切换该段的公式候选，再点一次取消。 -->
    <div v-if="showSegRow && !disabled && !tidy" class="solve-editor__segs" data-test="solve-formula-segments">
      <span class="solve-editor__segs-label">可转写段：</span>
      <button
        v-for="(seg, i) in segments"
        :key="`${seg.start}-${seg.end}-${seg.text}`"
        type="button"
        class="solve-editor__seg"
        :class="{
          'solve-editor__seg--active': i === activeSeg,
          'solve-editor__seg--chem': seg.kind === 'chem',
        }"
        :data-test="`solve-formula-seg-${i}`"
        :title="seg.kind === 'chem' ? '化学段：点击预览候选' : '数学段：点击预览候选'"
        @click="pickSegment(i)"
      >
        {{ seg.text }}
      </button>
    </div>
    <textarea
      v-show="!settled"
      ref="textarea"
      class="solve-editor__input"
      :value="modelValue"
      :placeholder="placeholder"
      :disabled="disabled"
      rows="2"
      spellcheck="false"
      data-test="solve-latex-input"
      @input="onInput"
      @keydown="onKeydown"
    />
    <!-- V2.2.0 口述公式候选：锚点移到输入框正下方，浮层向下展开覆盖——
         首步输入框贴面板顶时不再被边缘裁掉（需求⑪）；零高度锚点不占文档流，
         输入框与下方内容位置恒定，页面不上下跳动。 -->
    <div v-if="!disabled" class="solve-editor__suggest-slot">
      <FormulaSuggest
        :candidates="tidy ? visibleCandidates.slice(0, 3) : visibleCandidates"
        :active-index="suggestIndex"
        @pick="pickCandidate"
      />
    </div>
    <template v-if="tidy">
      <ol v-if="lines.length > 1" class="solve-editor__lines" data-test="solve-lines">
        <li v-for="(line, i) in lines" :key="i" :data-verdict="lineVerdicts[i]">
          <span class="solve-editor__line-no">
            式子 {{ i + 1 }}<b v-if="lineVerdicts[i]">{{ LINE_MARK[lineVerdicts[i]!] }}</b>
          </span>
          <TapFormulaEditor
            :model-value="line"
            :disabled="disabled"
            :desktop-ink="desktopInk"
            splittable
            @update:model-value="editLine(i, [$event])"
            @split="editLine(i, $event)"
          />
        </li>
      </ol>
      <TapFormulaEditor
        v-else-if="showTap"
        splittable
        @split="onTapEdit($event.join('\n'))"
        :model-value="modelValue"
        :desktop-ink="desktopInk"
        @update:model-value="onTapEdit"
      />
      <!-- KaTeX 产物（trust:false + throwOnError:false），与正文渲染同口径。 -->
      <div v-else-if="showPreview && previewHtml" class="solve-editor__preview" data-test="solve-latex-preview" v-html="previewHtml" />
      <slot name="notes" />
    </template>
    <div v-if="!settled" class="solve-editor__toolbar">
      <button
        type="button"
        class="solve-editor__panel-toggle"
        :disabled="disabled"
        data-test="solve-symbol-toggle"
        @click="panelOpen = !panelOpen"
      >
        {{ tidy ? "符号" : "符号面板" }}
      </button>
      <button
        v-if="canInk"
        type="button"
        class="solve-editor__panel-toggle"
        :disabled="disabled"
        :aria-pressed="inking"
        data-test="solve-ink-toggle"
        @click="inking = !inking"
      >
        手写
      </button>
      <button
        v-if="!tidy || canUndo"
        type="button"
        class="solve-editor__panel-toggle"
        :disabled="disabled || !canUndo"
        data-test="solve-undo"
        title="撤销（Ctrl+Z）"
        @click="undo"
      >
        撤销
      </button>
      <button
        v-if="!tidy || canRedo"
        type="button"
        class="solve-editor__panel-toggle"
        :disabled="disabled || !canRedo"
        data-test="solve-redo"
        title="恢复（Ctrl+Y）"
        @click="redo"
      >
        恢复
      </button>
      <span v-if="!tidy" class="solve-editor__hint">可直接口述中文公式 ·「/」快捷分数（空分母按回车撤销）</span>
      <div v-if="$slots.actions" class="solve-editor__actions"><slot name="actions" /></div>
    </div>
    <InkPad v-if="inking && !disabled" :multi="tidy" @use="onInk" @close="inking = false" />
    <div v-if="panelOpen" class="solve-editor__panel" data-test="solve-symbol-panel">
      <button
        v-for="sym in SYMBOLS"
        :key="sym.label"
        type="button"
        class="solve-editor__symbol"
        :disabled="disabled"
        @click="insertSymbol(sym.insert)"
      >
        {{ sym.label }}
      </button>
      <div class="solve-editor__chem-group" data-test="solve-set-panel">
        <span class="solve-editor__chem-title">集合</span>
        <button
          v-for="sym in SET_SYMBOLS"
          :key="`set-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-set-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
      <div class="solve-editor__chem-group" data-test="solve-logic-panel">
        <span class="solve-editor__chem-title">逻辑</span>
        <button
          v-for="sym in LOGIC_SYMBOLS"
          :key="`logic-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-logic-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
      <div class="solve-editor__chem-group" data-test="solve-deriv-panel">
        <span class="solve-editor__chem-title">导数</span>
        <button
          v-for="sym in DERIV_SYMBOLS"
          :key="`deriv-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-deriv-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
      <div class="solve-editor__chem-group" data-test="solve-interval-panel">
        <span class="solve-editor__chem-title">区间</span>
        <button
          v-for="sym in INTERVAL_SYMBOLS"
          :key="`interval-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-interval-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
      <div class="solve-editor__chem-group" data-test="solve-greek-panel">
        <span class="solve-editor__chem-title">希腊</span>
        <button
          v-for="sym in GREEK_SYMBOLS"
          :key="`greek-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-greek-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
      <div class="solve-editor__chem-group" data-test="solve-element-panel">
        <span class="solve-editor__chem-title">单质</span>
        <button
          v-for="sym in CHEM_ELEMENTS"
          :key="`element-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-element-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
      <div class="solve-editor__chem-group" data-test="solve-chem-panel">
        <span class="solve-editor__chem-title">化学</span>
        <button
          v-for="sym in CHEM_SYMBOLS"
          :key="`chem-${sym.label}`"
          type="button"
          class="solve-editor__symbol"
          :disabled="disabled"
          :data-test="`solve-chem-${sym.label}`"
          @click="insertSymbol(sym.insert)"
        >
          {{ sym.label }}
        </button>
      </div>
    </div>
    <template v-if="!tidy">
      <TapFormulaEditor
        v-if="showTap"
        :model-value="modelValue"
        :desktop-ink="desktopInk"
        @update:model-value="onTapEdit"
      />
      <button
        v-if="tappable && !tidy"
        type="button"
        class="solve-editor__panel-toggle solve-editor__tap-toggle"
        :aria-pressed="tapping"
        data-test="solve-tap-toggle"
        @click="tapping = !tapping"
      >
        {{ tapping ? "收起点选修改" : "点选修改这个式子" }}
      </button>
      <div
        v-if="showPreview"
        class="solve-editor__preview"
        :class="{ 'solve-editor__preview--empty': !previewHtml }"
        data-test="solve-latex-preview"
        aria-live="polite"
      >
        <!-- KaTeX 产物（trust:false + throwOnError:false），与正文渲染同口径。 -->
        <span v-if="previewHtml" v-html="previewHtml" />
        <span v-else class="solve-editor__preview-placeholder">预览区</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.solve-editor__lines {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  margin: 0;
  padding: 0;
  list-style: none;
}

.solve-editor__line-no {
  display: flex;
  gap: var(--sp-2);
  margin-bottom: var(--sp-1);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.solve-editor__lines [data-verdict="correct"] b {
  color: var(--co-answer-title);
}

.solve-editor__lines [data-verdict="incorrect"] b {
  color: var(--co-danger-title);
}

.solve-editor {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

/* V2.2.0 候选浮层槽：零高度锚点位于输入框正下方，候选框向下展开（top:100%），
   不占文档流 → 输入框不被往下顶、页面不上下乱动；首步贴面板顶也不被裁（需求⑪）。 */
/* 合并模式：外框一层，里面不再套框；式子在上、输入在下、工具在底。 */
.solve-editor--tidy {
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-3) var(--sp-2);
  border: 1px solid transparent;
  border-radius: var(--r-lg);
  background: var(--c-bg-sunken);
  transition: border-color 160ms ease;
  box-shadow: var(--nm-inset-sm);
}

.solve-editor--tidy:focus-within {
  border-color: var(--c-accent);
}

.solve-editor--tidy .solve-editor__input {
  min-height: 52px;
  padding: 0;
  border: 0;
  background: transparent;
  /* 外框已经是凹槽，里面的输入不再自己凹一层，否则看着像框里套框。 */
  border-radius: 0;
  box-shadow: none;
  font-family: inherit;
  /* 小于 16px 时 iOS 聚焦会整页放大。 */
  font-size: 1rem;
  line-height: 1.6;
  resize: none;
}

/* 候选在框内排开：浮层会盖住下面的「写成式子」和「提交」。 */
.solve-editor--tidy .solve-editor__suggest-slot {
  height: auto;
}

.solve-editor--tidy .solve-editor__suggest-slot > .formula-suggest {
  position: static;
  max-height: none;
  flex-flow: row wrap;
  padding: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  backdrop-filter: none;
}

.solve-editor--tidy :deep(.formula-suggest__title),
.solve-editor--tidy :deep(.formula-suggest__tex) {
  display: none;
}

.solve-editor--tidy :deep(.formula-suggest__item) {
  min-height: 36px;
  border-color: var(--c-border);
}

.solve-editor--tidy :deep(.formula-suggest__math) {
  max-width: 100%;
}

.solve-editor--tidy .solve-editor__toolbar {
  flex-wrap: wrap;
  padding-top: var(--sp-1);
}

.solve-editor--tidy .solve-editor__panel-toggle {
  border-color: transparent;
  background: transparent;
  box-shadow: none;
}

.solve-editor--tidy .solve-editor__panel-toggle:hover:not(:disabled),
.solve-editor--tidy .solve-editor__panel-toggle[aria-pressed="true"] {
  background: var(--c-bg-hover);
}

.solve-editor--tidy .solve-editor__preview {
  min-height: 0;
  padding: var(--sp-1) 0;
  border: 0;
  background: transparent;
}

.solve-editor--tidy :deep(.tap__stage) {
  padding: var(--sp-2);
  background: transparent;
  font-size: clamp(1.2rem, 3.4vw, 1.5rem);
}

.solve-editor__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-2);
  margin-left: auto;
}

@media (pointer: coarse) {
  .solve-editor--tidy .solve-editor__panel-toggle {
    min-height: 44px;
  }
}

.solve-editor__tap-toggle {
  align-self: flex-start;
}

.solve-editor__suggest-slot {
  position: relative;
  height: 0;
}

.solve-editor__suggest-slot > .formula-suggest {
  position: absolute;
  top: calc(100% + var(--sp-1));
  left: 0;
  right: 0;
  z-index: 30;
  max-height: min(50vh, 360px);
  overflow-y: auto;
}

.solve-editor__input {
  width: 100%;
  min-height: 44px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: var(--fs-sm);
  line-height: var(--lh-tight);
  resize: vertical;
  box-shadow: var(--nm-inset-sm);
}

.solve-editor__input:focus {
  outline: none;
  border-color: var(--c-accent);
}

.solve-editor__segs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
}

.solve-editor__segs-label {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.solve-editor__seg {
  max-width: 240px;
  min-height: 28px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-accent-soft);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.solve-editor__seg--chem {
  background: color-mix(in srgb, var(--c-success, #2e7d32) 14%, transparent);
}

.solve-editor__seg:hover,
.solve-editor__seg--active {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.solve-editor__toolbar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.solve-editor__panel-toggle {
  min-height: 32px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.solve-editor__panel-toggle:hover:not(:disabled) {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.solve-editor__hint {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.solve-editor__panel {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
  padding: var(--sp-2);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.solve-editor__symbol {
  min-width: 44px;
  min-height: 44px;
  padding: 0 var(--sp-2);
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.solve-editor__symbol:hover:not(:disabled) {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.solve-editor__chem-group {
  flex-basis: 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  padding-top: var(--sp-2);
  border-top: 1px dashed var(--c-border);
}

.solve-editor__chem-title {
  font-size: var(--fs-xs);
  font-weight: 650;
  color: var(--c-text-muted);
  padding-right: var(--sp-1);
}

.solve-editor__preview {
  min-height: 44px;
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  overflow-x: auto;
  box-shadow: var(--nm-inset-sm);
}

.solve-editor__preview-placeholder {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.solve-editor__fallback {
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  word-break: break-all;
}

.solve-editor--compact .solve-editor__input {
  min-height: 40px;
}

@media (max-width: 640px) {
  .solve-editor__symbol {
    min-height: 44px;
  }
}
</style>