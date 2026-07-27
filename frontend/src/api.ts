import type { DocumentPage, Job, SearchResponse, Stats } from "./types";

async function parseError(response: Response): Promise<Error> {
  try {
    const body = (await response.json()) as { detail?: string };
    return new Error(body.detail ?? `请求失败 (${response.status})`);
  } catch {
    return new Error(`请求失败 (${response.status})`);
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) throw await parseError(response);
  return response.json() as Promise<T>;
}

export const api = {
  health: async (): Promise<boolean> => {
    try {
      const response = await fetch("/health/ready");
      return response.ok;
    } catch {
      return false;
    }
  },
  stats: () => request<Stats>("/api/v1/stats"),
  documents: (offset = 0, limit = 50) =>
    request<DocumentPage>(`/api/v1/documents?offset=${offset}&limit=${limit}`),
  upload: (form: FormData) =>
    request<{ document_id: string; job_id: string; status: string }>("/api/v1/documents", {
      method: "POST",
      body: form
    }),
  job: (id: string) => request<Job>(`/api/v1/ingestion-jobs/${id}`),
  reindex: (id: string) =>
    request<{ job_id: string }>(`/api/v1/documents/${id}/reindex`, { method: "POST" }),
  search: (query: string) =>
    request<SearchResponse>("/api/v1/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query })
    })
};

export async function streamChat(
  query: string,
  conversationId: string | null,
  onEvent: (event: string, data: string) => void
): Promise<void> {
  const response = await fetch("/api/v1/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, conversation_id: conversationId })
  });
  if (!response.ok) throw await parseError(response);
  if (!response.body) throw new Error("浏览器不支持流式响应");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const event = block.match(/^event: (.+)\r?$/m)?.[1] ?? "message";
      const data = block
        .split(/\r?\n/)
        .filter((line) => line.startsWith("data: "))
        .map((line) => line.slice(6))
        .join("\n");
      onEvent(event, data);
    }
  }
}
