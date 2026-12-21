/** Account-synced personal project workspaces (v2.5.0). */

import { apiGet, apiPut } from "./client";
import type { Project } from "@/types/project";

export interface ProjectWorkspace {
  projects: Project[];
  revision: number;
  updated_at: string | null;
}

export function fetchProjectWorkspace(): Promise<ProjectWorkspace> {
  return apiGet<ProjectWorkspace>("/projects/workspace");
}

export function saveProjectWorkspace(
  projects: Project[],
  revision: number,
): Promise<ProjectWorkspace> {
  return apiPut<ProjectWorkspace>("/projects/workspace", { projects, revision });
}
