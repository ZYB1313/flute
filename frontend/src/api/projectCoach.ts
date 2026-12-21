/** Blocker-focused Q&A uses the same SSE event shape as normal AI chat. */

import { BASE_URL } from "./client";
import { errorFromResponse, fetchSseWithRefresh, parseFrame, type AiStreamEvent } from "./aiStream";

export interface ProjectCoachBlocker {
  title: string;
  source: string;
  work: string;
  next_step: string;
  refs: string[];
}

export interface ProjectCoachParams {
  project_id: string;
  project_title: string;
  project_source: string;
  blocker_id: string;
  blocker: ProjectCoachBlocker;
  messages: { role: "user" | "assistant"; content: string }[];
  signal?: AbortSignal;
}

export async function* streamProjectCoach(
  params: ProjectCoachParams,
): AsyncGenerator<AiStreamEvent> {
  const { signal, ...payload } = params;
  const response = await fetchSseWithRefresh(`${BASE_URL}/projects/coach`, {
    method: "POST",
    credentials: "include",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await errorFromResponse(response);
  if (!(response.headers.get("content-type") ?? "").includes("text/event-stream")) {
    throw await errorFromResponse(response);
  }
  if (!response.body) throw new Error("连接中断，请稍后重试");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut = buffer.indexOf("\n\n");
      while (cut !== -1) {
        const frame = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const event = parseFrame(frame);
        if (event) yield event;
        cut = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      const event = parseFrame(buffer);
      if (event) yield event;
    }
  } finally {
    reader.releaseLock();
  }
}
