/**
 * V2.1.2（需求6「做」/PBL）：项目与卡点的本地工作台数据。
 *
 * 用户口径「视觉上的后端先不用做」→ 本期项目/卡点全部落在本机
 * localStorage（键 kbsite.projects），手动建卡点，不接后端项目模型。
 * 后续接入后端时，本 store 是唯一替换面：视图只认这里的投影与动作。
 *
 * 语义纪律：卡点三态 open/asking/resolved 对应 callout 的琥珀/蓝/绿边线，
 * 不引入第六语义色；卡点卡不预置标准解法（防泄露纪律的 PBL 延伸）。
 */

import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";

/** 卡点状态：待解决（琥珀）→ 求助中（蓝）→ 已解决（绿）。 */
export type BlockerStatus = "open" | "asking" | "resolved";

export const BLOCKER_STATUS_LABELS: Record<BlockerStatus, string> = {
  open: "待解决",
  asking: "求助中",
  resolved: "已解决",
};

/** 项目日志一条：时间 + 人话描述。 */
export interface ProjectLogEntry {
  id: string;
  at: string;
  text: string;
}

/** 一个卡点：结构化卡片流里的一张卡。 */
export interface ProjectBlocker {
  id: string;
  title: string;
  /** 来源场景（如「电赛·电源纹波」），中性灰标签，可空。 */
  source: string;
  status: BlockerStatus;
  /** 演算区草稿（LaTeX 或中文思路，公式管线同陪写）。 */
  work: string;
  /** 下一步打算做什么（首页项目条也读它）。 */
  nextStep: string;
  /** 引用 chip：本期手动填写「知识点 · 书名」，后续接图谱/笔记引用。 */
  refs: string[];
  createdAt: string;
}

export interface Project {
  id: string;
  title: string;
  source: string;
  blockers: ProjectBlocker[];
  log: ProjectLogEntry[];
  createdAt: string;
}

const STORAGE_KEY = "kbsite.projects";

let seq = 0;
function newId(prefix: string): string {
  seq += 1;
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().slice(0, 8)
      : Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now().toString(36)}-${seq}-${rand}`;
}

/** 读本地存储；坏 JSON/形状不对一律兜底为空，不白屏。 */
function readStored(): Project[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const out: Project[] = [];
    for (const item of parsed) {
      if (!item || typeof item !== "object") continue;
      const p = item as Record<string, unknown>;
      if (typeof p.id !== "string" || typeof p.title !== "string") continue;
      const blockers: ProjectBlocker[] = [];
      if (Array.isArray(p.blockers)) {
        for (const b of p.blockers) {
          if (!b || typeof b !== "object") continue;
          const r = b as Record<string, unknown>;
          if (typeof r.id !== "string" || typeof r.title !== "string") continue;
          const status = r.status;
          blockers.push({
            id: r.id,
            title: r.title,
            source: typeof r.source === "string" ? r.source : "",
            status:
              status === "asking" || status === "resolved" ? status : "open",
            work: typeof r.work === "string" ? r.work : "",
            nextStep: typeof r.nextStep === "string" ? r.nextStep : "",
            refs: Array.isArray(r.refs)
              ? r.refs.filter((x): x is string => typeof x === "string")
              : [],
            createdAt: typeof r.createdAt === "string" ? r.createdAt : "",
          });
        }
      }
      const log: ProjectLogEntry[] = [];
      if (Array.isArray(p.log)) {
        for (const e of p.log) {
          if (!e || typeof e !== "object") continue;
          const r = e as Record<string, unknown>;
          if (typeof r.id !== "string" || typeof r.text !== "string") continue;
          log.push({
            id: r.id,
            at: typeof r.at === "string" ? r.at : "",
            text: r.text,
          });
        }
      }
      out.push({
        id: p.id,
        title: p.title,
        source: typeof p.source === "string" ? p.source : "",
        blockers,
        log,
        createdAt: typeof p.createdAt === "string" ? p.createdAt : "",
      });
    }
    return out;
  } catch {
    return [];
  }
}

export const useProjectStore = defineStore("project", () => {
  const projects = ref<Project[]>(readStored());
  /** 当前打开的项目（深链 ?project= 会写它）。 */
  const activeProjectId = ref<string | null>(projects.value[0]?.id ?? null);
  /** 左栏选中的卡点。 */
  const activeBlockerId = ref<string | null>(null);

  watch(
    projects,
    (value) => {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
      } catch {
        // 隐私模式写不进也不阻断：内存态仍可用。
      }
    },
    // flush:"sync"：随写随存。默认 pre 刷新要等组件渲染周期，纯 store
    // 用法（无挂载组件）下变更会迟迟不落盘，刷新页面即丢。
    { deep: true, flush: "sync" },
  );

  const activeProject = computed<Project | null>(
    () => projects.value.find((p) => p.id === activeProjectId.value) ?? null,
  );

  /** 第一个未解决卡点（首页项目条与画布默认焦点）。 */
  const currentBlocker = computed<ProjectBlocker | null>(() => {
    const project = activeProject.value;
    if (!project) return null;
    return project.blockers.find((b) => b.status !== "resolved") ?? null;
  });

  function findProject(id: string): Project | null {
    return projects.value.find((p) => p.id === id) ?? null;
  }

  function findBlocker(projectId: string, blockerId: string): ProjectBlocker | null {
    return findProject(projectId)?.blockers.find((b) => b.id === blockerId) ?? null;
  }

  function appendLog(project: Project, text: string): void {
    project.log.push({ id: newId("log"), at: new Date().toISOString(), text });
  }

  /** 建项目；标题去首尾空白，空标题拒绝（返回空串）。 */
  function createProject(title: string, source = ""): string {
    const name = title.trim();
    if (!name) return "";
    const project: Project = {
      id: newId("proj"),
      title: name,
      source: source.trim(),
      blockers: [],
      log: [],
      createdAt: new Date().toISOString(),
    };
    appendLog(project, `创建了项目「${name}」`);
    projects.value.push(project);
    activeProjectId.value = project.id;
    activeBlockerId.value = null;
    return project.id;
  }

  function removeProject(id: string): void {
    const idx = projects.value.findIndex((p) => p.id === id);
    if (idx < 0) return;
    projects.value.splice(idx, 1);
    if (activeProjectId.value === id) {
      activeProjectId.value = projects.value[0]?.id ?? null;
      activeBlockerId.value = null;
    }
  }

  /** 建卡点：默认待解决。 */
  function addBlocker(projectId: string, title: string, source = ""): string {
    const project = findProject(projectId);
    const name = title.trim();
    if (!project || !name) return "";
    const blocker: ProjectBlocker = {
      id: newId("blk"),
      title: name,
      source: source.trim(),
      status: "open",
      work: "",
      nextStep: "",
      refs: [],
      createdAt: new Date().toISOString(),
    };
    project.blockers.push(blocker);
    appendLog(project, `新增卡点「${name}」（待解决）`);
    activeBlockerId.value = blocker.id;
    return blocker.id;
  }

  function removeBlocker(projectId: string, blockerId: string): void {
    const project = findProject(projectId);
    if (!project) return;
    const idx = project.blockers.findIndex((b) => b.id === blockerId);
    if (idx < 0) return;
    const [removed] = project.blockers.splice(idx, 1);
    appendLog(project, `移除了卡点「${removed.title}」`);
    if (activeBlockerId.value === blockerId) activeBlockerId.value = null;
  }

  /** 状态流转；同态重复设置不重复记日志。 */
  function setBlockerStatus(
    projectId: string,
    blockerId: string,
    status: BlockerStatus,
  ): void {
    const project = findProject(projectId);
    const blocker = findBlocker(projectId, blockerId);
    if (!project || !blocker || blocker.status === status) return;
    blocker.status = status;
    appendLog(project, `卡点「${blocker.title}」→ ${BLOCKER_STATUS_LABELS[status]}`);
  }

  function updateBlockerWork(projectId: string, blockerId: string, work: string): void {
    const blocker = findBlocker(projectId, blockerId);
    if (blocker) blocker.work = work;
  }

  function updateBlockerNextStep(projectId: string, blockerId: string, next: string): void {
    const blocker = findBlocker(projectId, blockerId);
    if (blocker) blocker.nextStep = next;
  }

  /** 加引用 chip（手动填写；去空白、去重）。 */
  function addRef(projectId: string, blockerId: string, label: string): void {
    const blocker = findBlocker(projectId, blockerId);
    const text = label.trim();
    if (!blocker || !text || blocker.refs.includes(text)) return;
    blocker.refs.push(text);
  }

  function removeRef(projectId: string, blockerId: string, index: number): void {
    const blocker = findBlocker(projectId, blockerId);
    if (!blocker || index < 0 || index >= blocker.refs.length) return;
    blocker.refs.splice(index, 1);
  }

  function selectProject(id: string): void {
    if (findProject(id)) {
      activeProjectId.value = id;
      activeBlockerId.value = null;
    }
  }

  function selectBlocker(id: string): void {
    activeBlockerId.value = id;
  }

  return {
    projects,
    activeProjectId,
    activeBlockerId,
    activeProject,
    currentBlocker,
    createProject,
    removeProject,
    addBlocker,
    removeBlocker,
    setBlockerStatus,
    updateBlockerWork,
    updateBlockerNextStep,
    addRef,
    removeRef,
    selectProject,
    selectBlocker,
  };
});
