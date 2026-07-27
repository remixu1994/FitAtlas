export type ViewName = "chat" | "search" | "import" | "library";

export interface Stats {
  documents: number;
  published: number;
  chunks: number;
}

export interface DocumentItem {
  id: string;
  title: string;
  platform: string;
  original_url: string | null;
  author: string | null;
  published_at: string | null;
  language: string;
  filename: string;
  status: "draft" | "processing" | "published" | "failed";
  tags: string[];
  created_at: string;
}

export interface DocumentPage {
  items: DocumentItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface Citation {
  id: string;
  chunk_id: string;
  document_id: string;
  title: string;
  platform: string;
  original_url: string | null;
  author: string | null;
  page_number: number | null;
  heading_path: string[];
  start_time: string | null;
  end_time: string | null;
}

export interface SearchHit {
  citation: Citation;
  content: string;
  score: number;
  vector_rank: number | null;
  keyword_rank: number | null;
}

export interface SearchResponse {
  query: string;
  normalized_query: string;
  results: SearchHit[];
}

export interface Job {
  id: string;
  document_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  stage: string;
  error: string | null;
  attempts: number;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  medicalNotice?: boolean;
  streaming?: boolean;
}
