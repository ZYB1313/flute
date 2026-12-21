/** Shared shape for local cache, account sync and export backups (v2.5.0). */

export type BlockerStatus = "open" | "asking" | "resolved";

export const BLOCKER_STATUS_LABELS: Record<BlockerStatus, string> = {
  open: "待解决",
  asking: "求助中",
  resolved: "已解决",
};

export interface ProjectLogEntry {
  id: string;
  at: string;
  text: string;
}

export interface ProjectBlocker {
  id: string;
  title: string;
  source: string;
  status: BlockerStatus;
  work: string;
  nextStep: string;
  refs: string[];
  createdAt: string;
}

export interface ProjectIdea {
  id: string;
  title: string;
  content: string;
  blockerId: string;
  createdAt: string;
}

export interface Project {
  id: string;
  title: string;
  source: string;
  blockers: ProjectBlocker[];
  ideas: ProjectIdea[];
  log: ProjectLogEntry[];
  createdAt: string;
}
