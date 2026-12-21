/** Export/import helpers for the personal project book (schema version 1). */

import type { BlockerStatus, Project, ProjectBlocker, ProjectIdea } from "@/types/project";

export const PROJECT_BACKUP_FORMAT = "flute.project-book";
export const PROJECT_BACKUP_VERSION = 1;

function obj(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : null;
}

function text(value: unknown, limit: number): string {
  return typeof value === "string" ? value.slice(0, limit) : "";
}

function statusOf(value: unknown): BlockerStatus {
  return value === "asking" || value === "resolved" ? value : "open";
}

function blockerOf(raw: unknown): ProjectBlocker | null {
  const b = obj(raw);
  if (!b || typeof b.id !== "string" || typeof b.title !== "string" || !b.id || !b.title) return null;
  return {
    id: b.id.slice(0, 80),
    title: b.title.slice(0, 120),
    source: text(b.source, 80),
    status: statusOf(b.status),
    work: text(b.work, 30000),
    nextStep: text(b.nextStep, 500),
    refs: Array.isArray(b.refs)
      ? b.refs.filter((item): item is string => typeof item === "string").slice(0, 30).map((x) => x.slice(0, 120))
      : [],
    createdAt: text(b.createdAt, 40),
  };
}

function ideaOf(raw: unknown): ProjectIdea | null {
  const x = obj(raw);
  if (!x || typeof x.id !== "string" || typeof x.title !== "string" || typeof x.content !== "string") {
    return null;
  }
  if (!x.id || !x.title.trim() || !x.content.trim()) return null;
  return {
    id: x.id.slice(0, 80),
    title: x.title.slice(0, 120),
    content: x.content.slice(0, 8000),
    blockerId: typeof x.blockerId === "string" ? x.blockerId.slice(0, 80) : "",
    createdAt: text(x.createdAt, 40),
  };
}

/** Lenient normaliser for localStorage and untrusted backup files. */
export function parseProjectList(raw: unknown): Project[] {
  if (!Array.isArray(raw)) return [];
  const result: Project[] = [];
  for (const item of raw.slice(0, 50)) {
    const p = obj(item);
    if (!p || typeof p.id !== "string" || typeof p.title !== "string" || !p.id.trim() || !p.title.trim()) {
      continue;
    }
    const blockers = Array.isArray(p.blockers)
      ? p.blockers.slice(0, 100).map(blockerOf).filter((x): x is ProjectBlocker => x !== null)
      : [];
    const ideas = Array.isArray(p.ideas)
      ? p.ideas.slice(0, 300).map(ideaOf).filter((x): x is ProjectIdea => x !== null)
      : [];
    const log = Array.isArray(p.log)
      ? p.log
          .slice(0, 1000)
          .map((entry) => {
            const e = obj(entry);
            if (!e || typeof e.id !== "string" || typeof e.text !== "string") return null;
            return { id: e.id.slice(0, 80), at: text(e.at, 40), text: e.text.slice(0, 1000) };
          })
          .filter((x): x is { id: string; at: string; text: string } => x !== null)
      : [];
    result.push({
      id: p.id.slice(0, 80),
      title: p.title.slice(0, 120),
      source: text(p.source, 120),
      blockers,
      ideas,
      log,
      createdAt: text(p.createdAt, 40),
    });
  }
  return result;
}

export function buildProjectBackup(projects: Project[]): string {
  return JSON.stringify(
    {
      format: PROJECT_BACKUP_FORMAT,
      version: PROJECT_BACKUP_VERSION,
      exported_at: new Date().toISOString(),
      projects,
    },
    null,
    2,
  );
}

/** Strict enough to reject unrelated JSON instead of silently importing an empty list. */
export function parseProjectBackup(fileText: string): Project[] {
  let raw: unknown;
  try {
    raw = JSON.parse(fileText);
  } catch {
    throw new Error("这不是有效的项目本备份文件");
  }
  let list: unknown = raw;
  const envelope = obj(raw);
  if (envelope && !Array.isArray(raw)) {
    if (envelope.format !== PROJECT_BACKUP_FORMAT) {
      throw new Error("这不是 Flute 项目本备份文件");
    }
    if (envelope.version !== PROJECT_BACKUP_VERSION) {
      throw new Error("备份文件版本暂不支持");
    }
    list = envelope.projects;
  }
  if (!Array.isArray(list) || list.length > 50) {
    throw new Error("备份文件里的项目列表格式不正确");
  }
  const projects = parseProjectList(list);
  if (projects.length !== list.length || new Set(projects.map((p) => p.id)).size !== projects.length) {
    throw new Error("备份文件里有不完整或重复的项目，未导入");
  }
  return projects;
}

/** Imported projects with the same id replace local ones; others are appended. */
export function mergeProjectBackups(current: Project[], incoming: Project[]): Project[] {
  const byId = new Map(current.map((project) => [project.id, project]));
  for (const project of incoming) byId.set(project.id, project);
  return [...byId.values()];
}
