/**
 * V2.5.0：自己的项目 / 我的项目本。
 *
 * 本机 localStorage 是离线缓存，登录账号的 `project_workspaces` 是同步真相源。
 * 首次加载：云端为空而上载本机旧数据；云端已有数据则载入；两边都有不同数据或
 * 离线编辑撞上新版本时进入显式冲突态，不静默覆盖任何一边。导出文件与接口共用
 * 同一份白名单结构（含 AI 想法卡）。
 *
 * 卡点三态 open/asking/resolved 对应 callout 的琥珀/蓝/绿边线；AI 想法卡是
 * 用户从问答中主动收下的建议卡，不等于平台给的标准答案。
 */

import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";

import { ApiError } from "@/api/client";
import {
  fetchProjectWorkspace,
  saveProjectWorkspace,
  type ProjectWorkspace,
} from "@/api/projects";
import {
  BLOCKER_STATUS_LABELS,
  type BlockerStatus,
  type Project,
  type ProjectBlocker,
  type ProjectIdea,
  type ProjectLogEntry,
} from "@/types/project";
import {
  buildProjectBackup,
  mergeProjectBackups,
  parseProjectBackup,
  parseProjectList,
} from "@/utils/projectBackup";

export { BLOCKER_STATUS_LABELS };
export type { BlockerStatus, Project, ProjectBlocker, ProjectIdea, ProjectLogEntry };

const STORAGE_KEY = "kbsite.projects";
const OWNER_KEY = "kbsite.projects.owner";
const SYNC_DEBOUNCE_MS = 900;

export type CloudSyncState = "local" | "syncing" | "synced" | "offline" | "conflict" | "error";

let seq = 0;
function newId(prefix: string): string {
  seq += 1;
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().slice(0, 8)
      : Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now().toString(36)}-${seq}-${rand}`;
}

function readStored(): Project[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? parseProjectList(JSON.parse(raw) as unknown) : [];
  } catch {
    return [];
  }
}

function persistLocal(value: Project[]): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
  } catch {
    // 隐私模式写不进也不阻断：内存态仍可用。
  }
}

function ownerStored(): string {
  try {
    return localStorage.getItem(OWNER_KEY) ?? "";
  } catch {
    return "";
  }
}

function storeOwner(ownerId: string): void {
  try {
    localStorage.setItem(OWNER_KEY, ownerId);
  } catch {
    // 无本地存储时仍可在线同步；下一次打开再取云端。
  }
}

function ideaTitle(content: string): string {
  const first = content
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find(Boolean);
  if (!first) return "AI 想法";
  const plain = first
    .replace(/^#{1,6}\s*/, "")
    .replace(/^[-*+]\s+/, "")
    .replace(/^\d+[.、)]\s*/, "")
    .replace(/[*_`~>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  return (plain || "AI 想法").slice(0, 36);
}

export const useProjectStore = defineStore("project", () => {
  const projects = ref<Project[]>(readStored());
  const activeProjectId = ref<string | null>(projects.value[0]?.id ?? null);
  const activeBlockerId = ref<string | null>(null);

  const cloudState = ref<CloudSyncState>("local");
  const cloudRevision = ref<number | null>(null);
  const cloudUpdatedAt = ref<string | null>(null);
  const cloudError = ref<string | null>(null);
  const cloudConflict = ref<ProjectWorkspace | null>(null);
  const cloudReady = ref(false);

  let cloudOwner: string | null = null;
  let localDirty = false;
  let applyingRemote = false;
  let saveTimer: ReturnType<typeof setTimeout> | null = null;
  let syncInFlight: Promise<void> | null = null;
  let syncEpoch = 0;

  function clearSyncTimer(): void {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
  }

  function scheduleSync(): void {
    if (!cloudReady.value || !cloudOwner || cloudState.value === "conflict") return;
    clearSyncTimer();
    saveTimer = setTimeout(() => {
      saveTimer = null;
      void pushLocal(syncEpoch);
    }, SYNC_DEBOUNCE_MS);
  }

  watch(
    projects,
    (value) => {
      persistLocal(value);
      if (!applyingRemote) {
        localDirty = true;
        scheduleSync();
      }
    },
    { deep: true, flush: "sync" },
  );

  const activeProject = computed<Project | null>(
    () => projects.value.find((p) => p.id === activeProjectId.value) ?? null,
  );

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

  function createProject(title: string, source = ""): string {
    const name = title.trim();
    if (!name) return "";
    const project: Project = {
      id: newId("proj"),
      title: name,
      source: source.trim(),
      blockers: [],
      ideas: [],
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

  function setBlockerStatus(projectId: string, blockerId: string, status: BlockerStatus): void {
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

  function addIdea(
    projectId: string,
    input: { content: string; title?: string; blockerId?: string },
  ): string {
    const project = findProject(projectId);
    const content = input.content.trim();
    if (!project || !content) return "";
    if (!Array.isArray(project.ideas)) project.ideas = [];
    const title = (input.title?.trim() || ideaTitle(content)).slice(0, 120);
    const blockerId = input.blockerId ?? activeBlockerId.value ?? "";
    const idea: ProjectIdea = {
      id: newId("idea"),
      title,
      content: content.slice(0, 8000),
      blockerId,
      createdAt: new Date().toISOString(),
    };
    project.ideas.push(idea);
    appendLog(project, `把 AI 想法「${title}」收进了画板`);
    return idea.id;
  }

  function removeIdea(projectId: string, ideaId: string): void {
    const project = findProject(projectId);
    if (!project) return;
    const idx = project.ideas.findIndex((idea) => idea.id === ideaId);
    if (idx < 0) return;
    const [removed] = project.ideas.splice(idx, 1);
    appendLog(project, `移除了 AI 想法「${removed.title}」`);
  }

  function useIdeaAsNextStep(projectId: string, ideaId: string): boolean {
    const project = findProject(projectId);
    if (!project) return false;
    const idea = project.ideas.find((item) => item.id === ideaId);
    if (!idea) return false;
    const blocker =
      project.blockers.find((item) => item.id === idea.blockerId) ??
      project.blockers.find((item) => item.id === activeBlockerId.value) ??
      project.blockers.find((item) => item.status !== "resolved") ??
      project.blockers[0];
    if (!blocker) return false;
    blocker.nextStep = idea.title.slice(0, 80);
    if (blocker.status === "open") blocker.status = "asking";
    appendLog(project, `把 AI 想法「${idea.title}」设为「${blocker.title}」的下一步`);
    return true;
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

  // -----------------------------------------------------------------------
  // Account sync. Call prepareAccount synchronously in the view setup before
  // rendering, then loadFromCloud(ownerId).
  // -----------------------------------------------------------------------

  function prepareAccount(ownerId: string): void {
    if (cloudOwner === ownerId) return;
    const previous = ownerStored();
    if (previous && previous !== ownerId) {
      // Never show or upload the previous account's local snapshot. Its cloud
      // row (if it had synced) remains intact for that account.
      syncEpoch += 1;
      clearSyncTimer();
      applyingRemote = true;
      projects.value = [];
      activeProjectId.value = null;
      activeBlockerId.value = null;
      applyingRemote = false;
      localDirty = false;
      cloudReady.value = false;
      cloudRevision.value = null;
      cloudUpdatedAt.value = null;
      cloudConflict.value = null;
      cloudError.value = null;
      cloudState.value = "local";
      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch {
        // ignore storage denial
      }
    }
    cloudOwner = ownerId;
    storeOwner(ownerId);
  }

  function applyRemote(remote: ProjectWorkspace): void {
    applyingRemote = true;
    projects.value = parseProjectList(remote.projects);
    if (!projects.value.some((project) => project.id === activeProjectId.value)) {
      activeProjectId.value = projects.value[0]?.id ?? null;
      activeBlockerId.value = null;
    }
    applyingRemote = false;
    cloudReady.value = true;
    cloudRevision.value = remote.revision;
    cloudUpdatedAt.value = remote.updated_at;
    cloudConflict.value = null;
    cloudError.value = null;
    localDirty = false;
    cloudState.value = "synced";
  }

  function errorMessage(err: unknown): string {
    return err instanceof Error ? err.message : "同步失败，请稍后重试";
  }

  function currentCloudState(): CloudSyncState {
    return cloudState.value;
  }

  async function pushLocal(epoch: number): Promise<void> {
    if (!cloudOwner || epoch !== syncEpoch) return;
    if (syncInFlight) {
      await syncInFlight;
      if (epoch === syncEpoch && localDirty) scheduleSync();
      return;
    }
    const owner = cloudOwner;
    const sent = JSON.stringify(projects.value);
    const baseRevision = cloudRevision.value ?? 0;
    cloudState.value = "syncing";
    cloudError.value = null;
    const task = (async () => {
      try {
        const saved = await saveProjectWorkspace(JSON.parse(sent) as Project[], baseRevision);
        if (epoch !== syncEpoch || cloudOwner !== owner) return;
        cloudReady.value = true;
        cloudRevision.value = saved.revision;
        cloudUpdatedAt.value = saved.updated_at;
        cloudConflict.value = null;
        localDirty = JSON.stringify(projects.value) !== sent;
        cloudState.value = "synced";
      } catch (err) {
        if (epoch !== syncEpoch || cloudOwner !== owner) return;
        if (err instanceof ApiError && err.httpStatus === 409) {
          try {
            const remote = await fetchProjectWorkspace();
            if (epoch !== syncEpoch || cloudOwner !== owner) return;
            cloudConflict.value = remote;
            cloudRevision.value = remote.revision;
            cloudUpdatedAt.value = remote.updated_at;
            cloudState.value = "conflict";
            cloudError.value = null;
            return;
          } catch (fetchErr) {
            cloudState.value = "offline";
            cloudError.value = errorMessage(fetchErr);
            return;
          }
        }
        cloudState.value =
          err instanceof ApiError && (err.httpStatus === null || err.httpStatus === 0)
            ? "offline"
            : "error";
        cloudError.value = errorMessage(err);
      }
    })();
    syncInFlight = task;
    try {
      await task;
    } finally {
      if (syncInFlight === task) syncInFlight = null;
    }
    const stateAfterPush = currentCloudState();
    if (epoch === syncEpoch && localDirty && stateAfterPush === "synced") scheduleSync();
  }

  async function loadFromCloud(ownerId: string): Promise<void> {
    prepareAccount(ownerId);
    if (cloudOwner !== ownerId) return;
    if (syncInFlight) await syncInFlight;
    const epoch = ++syncEpoch;
    clearSyncTimer();
    cloudState.value = "syncing";
    cloudError.value = null;
    let remote: ProjectWorkspace;
    try {
      remote = await fetchProjectWorkspace();
    } catch (err) {
      if (epoch !== syncEpoch || cloudOwner !== ownerId) return;
      cloudState.value = "offline";
      cloudError.value = errorMessage(err);
      return;
    }
    if (epoch !== syncEpoch || cloudOwner !== ownerId) return;
    // JSONB does not preserve object key order. Normalise through the same
    // parser before comparing so an unchanged cache is not mistaken for a
    // conflict after a page reload.
    remote = { ...remote, projects: parseProjectList(remote.projects) };
    cloudReady.value = true;
    if (remote.revision === 0) {
      cloudRevision.value = 0;
      cloudUpdatedAt.value = null;
      if (projects.value.length > 0) {
        localDirty = true;
        await pushLocal(epoch);
      } else {
        localDirty = false;
        cloudState.value = "synced";
      }
      return;
    }
    if (JSON.stringify(remote.projects) === JSON.stringify(projects.value)) {
      cloudRevision.value = remote.revision;
      cloudUpdatedAt.value = remote.updated_at;
      cloudConflict.value = null;
      localDirty = false;
      cloudState.value = "synced";
      return;
    }
    if (cloudRevision.value === null) {
      if (projects.value.length === 0) {
        applyRemote(remote);
      } else {
        cloudConflict.value = remote;
        cloudRevision.value = remote.revision;
        cloudUpdatedAt.value = remote.updated_at;
        cloudState.value = "conflict";
      }
      return;
    }
    if (remote.revision > cloudRevision.value) {
      if (!localDirty) {
        applyRemote(remote);
      } else {
        cloudConflict.value = remote;
        cloudRevision.value = remote.revision;
        cloudUpdatedAt.value = remote.updated_at;
        cloudState.value = "conflict";
      }
      return;
    }
    if (localDirty) scheduleSync();
    else cloudState.value = "synced";
  }

  async function resolveCloudConflict(choice: "cloud" | "local"): Promise<void> {
    const remote = cloudConflict.value;
    if (!remote) return;
    if (choice === "cloud") {
      applyRemote(remote);
      return;
    }
    cloudConflict.value = null;
    cloudReady.value = true;
    localDirty = true;
    await pushLocal(syncEpoch);
  }

  async function retryCloudSync(): Promise<void> {
    if (!cloudOwner) return;
    if (cloudState.value === "conflict") return;
    if (cloudRevision.value === null) {
      await loadFromCloud(cloudOwner);
    } else {
      if (syncInFlight) await syncInFlight;
      await pushLocal(syncEpoch);
    }
  }

  function exportBackup(): string {
    return buildProjectBackup(projects.value);
  }

  function importBackup(fileText: string): { added: number; updated: number; total: number } {
    const incoming = parseProjectBackup(fileText);
    const existingIds = new Set(projects.value.map((project) => project.id));
    let updated = 0;
    for (const project of incoming) if (existingIds.has(project.id)) updated += 1;
    const merged = mergeProjectBackups(projects.value, incoming);
    projects.value = merged;
    if (!projects.value.some((project) => project.id === activeProjectId.value)) {
      activeProjectId.value = projects.value[0]?.id ?? null;
      activeBlockerId.value = null;
    }
    return { added: incoming.length - updated, updated, total: incoming.length };
  }

  return {
    projects,
    activeProjectId,
    activeBlockerId,
    activeProject,
    currentBlocker,
    cloudState,
    cloudRevision,
    cloudUpdatedAt,
    cloudError,
    cloudConflict,
    prepareAccount,
    loadFromCloud,
    retryCloudSync,
    resolveCloudConflict,
    exportBackup,
    importBackup,
    createProject,
    removeProject,
    addBlocker,
    removeBlocker,
    setBlockerStatus,
    updateBlockerWork,
    updateBlockerNextStep,
    addRef,
    removeRef,
    addIdea,
    removeIdea,
    useIdeaAsNextStep,
    selectProject,
    selectBlocker,
  };
});
