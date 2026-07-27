import {
  Activity,
  ArrowUpRight,
  BookOpenText,
  Check,
  ChevronDown,
  Database,
  ExternalLink,
  FileText,
  FileUp,
  Library,
  LoaderCircle,
  MessageSquareText,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles
} from "lucide-react";
import {
  type ChangeEvent,
  type CSSProperties,
  type DragEvent,
  type FormEvent,
  type ReactNode,
  useEffect,
  useMemo,
  useRef,
  useState
} from "react";
import { api, streamChat } from "./api";
import type { ChatMessage, Citation, DocumentItem, SearchHit, Stats, ViewName } from "./types";

const NAVIGATION = [
  { id: "chat" as const, label: "知识问答", index: "01", icon: MessageSquareText },
  { id: "search" as const, label: "检索调试", index: "02", icon: Search },
  { id: "import" as const, label: "导入素材", index: "03", icon: FileUp },
  { id: "library" as const, label: "知识库", index: "04", icon: Library }
];

const VIEW_META: Record<ViewName, { eyebrow: string; title: string }> = {
  chat: { eyebrow: "ASK WITH EVIDENCE", title: "知识问答" },
  search: { eyebrow: "INSPECT RETRIEVAL", title: "检索调试" },
  import: { eyebrow: "BUILD THE CORPUS", title: "导入素材" },
  library: { eyebrow: "SOURCE OF TRUTH", title: "知识库" }
};

const EMPTY_STATS: Stats = { documents: 0, published: 0, chunks: 0 };
const LIBRARY_PAGE_SIZE = 25;

function createUuid(): string {
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = Math.floor(Math.random() * 256);
    }
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function todayInputValue(): string {
  const now = new Date();
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 10);
}

function isValidPublishedDate(value: string): boolean {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return false;
  const [, yearText, monthText, dayText] = match;
  const year = Number(yearText);
  const month = Number(monthText);
  const day = Number(dayText);
  const date = new Date(Date.UTC(year, month - 1, day));
  const isRealDate = date.getUTCFullYear() === year
    && date.getUTCMonth() === month - 1
    && date.getUTCDate() === day;
  return isRealDate && value <= todayInputValue();
}

function App() {
  const [view, setView] = useState<ViewName>("chat");
  const [stats, setStats] = useState<Stats>(EMPTY_STATS);
  const [healthy, setHealthy] = useState<boolean | null>(null);

  const refreshStatus = async () => {
    const [isHealthy, nextStats] = await Promise.all([
      api.health(),
      api.stats().catch(() => EMPTY_STATS)
    ]);
    setHealthy(isHealthy);
    setStats(nextStats);
  };

  useEffect(() => {
    void refreshStatus();
  }, []);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button className="brand" onClick={() => setView("chat")} aria-label="返回知识问答">
          <span className="brand-mark">FA</span>
          <span className="brand-copy">
            <strong>FitAtlas</strong>
            <small>KNOWLEDGE LAB</small>
          </span>
        </button>

        <nav className="primary-nav" aria-label="主导航">
          {NAVIGATION.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                className={`nav-item ${view === item.id ? "active" : ""}`}
                onClick={() => setView(item.id)}
              >
                <span className="nav-index">{item.index}</span>
                <Icon size={17} strokeWidth={1.7} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="system-state">
          <span className={`health-dot ${healthy === false ? "offline" : ""}`} />
          <span>{healthy === null ? "正在连接" : healthy ? "系统就绪" : "连接中断"}</span>
          <a href="/docs" target="_blank" rel="noreferrer">
            API <ArrowUpRight size={12} />
          </a>
        </div>
      </aside>

      <main className="workspace">
        <header className="topbar">
          <div>
            <p className="eyebrow">{VIEW_META[view].eyebrow}</p>
            <h1>{VIEW_META[view].title}</h1>
          </div>
          <div className="metrics" aria-label="知识库统计">
            <Metric value={stats.documents} label="文档" />
            <Metric value={stats.published} label="已发布" />
            <Metric value={stats.chunks} label="片段" />
          </div>
        </header>

        <div className="view-frame" key={view}>
          {view === "chat" && <ChatView />}
          {view === "search" && <SearchView />}
          {view === "import" && <ImportView onComplete={refreshStatus} />}
          {view === "library" && <LibraryView onChange={refreshStatus} />}
        </div>
      </main>

      <nav className="mobile-nav" aria-label="移动端导航">
        {NAVIGATION.map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.id}
              className={view === item.id ? "active" : ""}
              onClick={() => setView(item.id)}
            >
              <Icon size={19} />
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>
    </div>
  );
}

function Metric({ value, label }: { value: number; label: string }) {
  return (
    <div className="metric">
      <strong>{value.toLocaleString("zh-CN")}</strong>
      <span>{label}</span>
    </div>
  );
}

function SectionLead({ index, title, children }: { index: string; title: string; children: ReactNode }) {
  return (
    <header className="section-lead">
      <p className="section-index">{index}</p>
      <h2>{title}</h2>
      <p>{children}</p>
    </header>
  );
}

function ChatView() {
  const [query, setQuery] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [activeCitations, setActiveCitations] = useState<Citation[]>([]);
  const [loading, setLoading] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  const submit = async (event?: FormEvent, suggestedQuery?: string) => {
    event?.preventDefault();
    const question = (suggestedQuery ?? query).trim();
    if (!question || loading) return;
    setQuery("");
    setLoading(true);
    const assistantId = createUuid();
    setMessages((items) => [
      ...items,
      { id: createUuid(), role: "user", content: question },
      { id: assistantId, role: "assistant", content: "", streaming: true }
    ]);
    requestAnimationFrame(() => endRef.current?.scrollIntoView({ behavior: "smooth" }));

    try {
      await streamChat(question, conversationId, (eventName, data) => {
        if (eventName === "meta") {
          const meta = JSON.parse(data) as {
            conversation_id: string;
            citations: Citation[];
            medical_notice: boolean;
          };
          setConversationId(meta.conversation_id);
          setActiveCitations(meta.citations);
          setMessages((items) =>
            items.map((item) =>
              item.id === assistantId
                ? { ...item, citations: meta.citations, medicalNotice: meta.medical_notice }
                : item
            )
          );
        } else if (eventName === "token") {
          setMessages((items) =>
            items.map((item) =>
              item.id === assistantId ? { ...item, content: item.content + data } : item
            )
          );
        } else if (eventName === "error") {
          const detail = (JSON.parse(data) as { detail: string }).detail;
          throw new Error(detail);
        }
      });
    } catch (error) {
      setMessages((items) =>
        items.map((item) =>
          item.id === assistantId
            ? { ...item, content: error instanceof Error ? error.message : "问答失败" }
            : item
        )
      );
    } finally {
      setMessages((items) =>
        items.map((item) => (item.id === assistantId ? { ...item, streaming: false } : item))
      );
      setLoading(false);
    }
  };

  return (
    <section className="chat-layout">
      <div className="chat-main">
        {messages.length === 0 ? (
          <div className="chat-empty">
            <div className="signal-mark"><Sparkles size={20} /></div>
            <p className="section-index">01 / ASK</p>
            <h2>从知识片段中<br />找到可靠答案</h2>
            <p>每个回答都附带来源。没有证据时，FitAtlas 会明确告诉你。</p>
            <div className="prompt-row">
              {["RDL 时腰部不适可能是什么原因？", "深蹲时膝盖应该朝向哪里？", "卧推有哪些常见错误？"].map((item) => (
                <button key={item} onClick={() => void submit(undefined, item)}>{item}</button>
              ))}
            </div>
          </div>
        ) : (
          <div className="message-list" aria-live="polite">
            {messages.map((message) => (
              <article key={message.id} className={`message ${message.role}`}>
                <div className="message-role">{message.role === "user" ? "YOU" : "FITATLAS"}</div>
                {message.medicalNotice && (
                  <div className="medical-notice">
                    <ShieldAlert size={16} />
                    此回答不是医疗诊断；持续疼痛或受伤请咨询合格专业人员。
                  </div>
                )}
                <div className="message-content">
                  {message.content || <span className="typing"><i /><i /><i /></span>}
                </div>
              </article>
            ))}
            <div ref={endRef} />
          </div>
        )}

        <form className="composer" onSubmit={(event) => void submit(event)}>
          <textarea
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
            rows={1}
            placeholder="输入一个健身问题…"
            aria-label="健身问题"
          />
          <button className="primary-button icon-button" disabled={loading || !query.trim()}>
            {loading ? <LoaderCircle className="spin" size={18} /> : <ArrowUpRight size={18} />}
            <span>提问</span>
          </button>
        </form>
      </div>

      <aside className={`evidence-panel ${activeCitations.length ? "visible" : ""}`}>
        <div className="inspector-heading">
          <span>引用证据</span>
          <small>{activeCitations.length} SOURCES</small>
        </div>
        {activeCitations.length === 0 ? (
          <div className="inspector-empty">
            <BookOpenText size={25} strokeWidth={1.4} />
            <p>提问后，使用的知识来源会显示在这里。</p>
          </div>
        ) : (
          <div className="citation-stack">
            {activeCitations.map((citation) => <CitationLink key={citation.chunk_id} citation={citation} />)}
          </div>
        )}
      </aside>
    </section>
  );
}

function CitationLink({ citation }: { citation: Citation }) {
  const location = citation.page_number
    ? `第 ${citation.page_number} 页`
    : citation.start_time
      ? citation.start_time
      : citation.heading_path.at(-1);
  const content = (
    <>
      <span className="citation-id">{citation.id}</span>
      <span className="citation-copy">
        <strong>{citation.title}</strong>
        <small>{[citation.platform, citation.author, location].filter(Boolean).join(" · ")}</small>
      </span>
      {citation.original_url && <ExternalLink size={14} />}
    </>
  );
  return citation.original_url ? (
    <a className="citation-row" href={citation.original_url} target="_blank" rel="noreferrer">{content}</a>
  ) : <div className="citation-row">{content}</div>;
}

function SearchView() {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchHit[]>([]);
  const [normalized, setNormalized] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim()) return;
    setLoading(true);
    setError("");
    try {
      const response = await api.search(query.trim());
      setResults(response.results);
      setNormalized(response.normalized_query);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "检索失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="content-view">
      <SectionLead index="02 / RETRIEVE" title="检查召回质量">
        对照向量、关键词与融合排名，定位知识缺口和分块问题。
      </SectionLead>
      <form className="search-bar" onSubmit={(event) => void submit(event)}>
        <Search size={21} strokeWidth={1.5} />
        <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="输入要检索的动作、问题或术语" />
        <button className="primary-button" disabled={loading || !query.trim()}>
          {loading ? <LoaderCircle className="spin" size={17} /> : "运行检索"}
        </button>
      </form>
      {normalized && <p className="normalized-query">规范化查询 · {normalized}</p>}
      {error && <InlineError>{error}</InlineError>}
      <div className="search-results">
        {results.map((hit, index) => {
          const isExpanded = expanded === hit.citation.chunk_id;
          return (
            <article className="search-result" key={hit.citation.chunk_id} style={{ "--delay": `${index * 45}ms` } as CSSProperties}>
              <div className="result-number">{String(index + 1).padStart(2, "0")}</div>
              <button className="result-body" onClick={() => setExpanded(isExpanded ? null : hit.citation.chunk_id)}>
                <div className="result-heading">
                  <div><p>{hit.citation.platform}</p><h3>{hit.citation.title}</h3></div>
                  <ChevronDown className={isExpanded ? "rotated" : ""} size={18} />
                </div>
                <p className={isExpanded ? "expanded" : "clamped"}>{hit.content}</p>
              </button>
              <div className="score-rail">
                <Score label="RRF" value={hit.score.toFixed(4)} />
                <Score label="VECTOR" value={hit.vector_rank?.toString() ?? "—"} />
                <Score label="KEYWORD" value={hit.keyword_rank?.toString() ?? "—"} />
              </div>
            </article>
          );
        })}
        {!loading && normalized && results.length === 0 && <EmptyLine>没有达到相关度阈值的知识片段。</EmptyLine>}
      </div>
    </section>
  );
}

function Score({ label, value }: { label: string; value: string }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}

function ImportView({ onComplete }: { onComplete: () => Promise<void> }) {
  const [inputMode, setInputMode] = useState<"file" | "text">("file");
  const [file, setFile] = useState<File | null>(null);
  const [textContent, setTextContent] = useState("");
  const [dragging, setDragging] = useState(false);
  const [status, setStatus] = useState<{ tone: "idle" | "working" | "success" | "error"; text: string }>({
    tone: "idle",
    text: "素材会经过提取、分块、向量化后发布。"
  });
  const formRef = useRef<HTMLFormElement>(null);

  const selectFile = (nextFile?: File) => {
    if (nextFile) setFile(nextFile);
  };

  const pollJob = async (jobId: string) => {
    for (;;) {
      await new Promise((resolve) => window.setTimeout(resolve, 1500));
      const job = await api.job(jobId);
      setStatus({ tone: "working", text: `${job.status} · ${job.stage}` });
      if (job.status === "succeeded") {
        setStatus({ tone: "success", text: "入库完成，素材已经可以检索。" });
        await onComplete();
        return;
      }
      if (job.status === "failed") throw new Error(job.error ?? "素材处理失败");
    }
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const hasMaterial = inputMode === "file" ? Boolean(file) : Boolean(textContent.trim());
    if (!hasMaterial) return;
    const form = new FormData(event.currentTarget);
    if (inputMode === "file" && file) form.set("file", file);
    if (inputMode === "text") form.set("text_content", textContent);
    const publishedAt = form.get("published_at");
    if (typeof publishedAt === "string") {
      const value = publishedAt.trim();
      if (!value) {
        form.delete("published_at");
      } else if (!isValidPublishedDate(value)) {
        setStatus({ tone: "error", text: "发布日期必须是有效日期，且不能晚于今天。" });
        return;
      }
    }
    setStatus({ tone: "working", text: "正在上传素材…" });
    try {
      const created = await api.upload(form);
      setStatus({ tone: "working", text: "上传完成，等待处理任务…" });
      await pollJob(created.job_id);
      formRef.current?.reset();
      setFile(null);
      setTextContent("");
    } catch (cause) {
      setStatus({ tone: "error", text: cause instanceof Error ? cause.message : "上传失败" });
    }
  };

  const drop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    setDragging(false);
    selectFile(event.dataTransfer.files[0]);
  };

  return (
    <section className="content-view">
      <SectionLead index="03 / INGEST" title="导入可追溯素材">
        上传 Markdown、TXT、文本型 PDF，或直接粘贴正文；来源信息会跟随每一个知识片段。
      </SectionLead>
      <form className="upload-form" onSubmit={(event) => void submit(event)} ref={formRef}>
        <div className="ingest-mode-tabs" aria-label="素材输入方式">
          <button type="button" className={inputMode === "file" ? "active" : ""} aria-pressed={inputMode === "file"} onClick={() => setInputMode("file")}>
            <FileUp size={16} />上传文件
          </button>
          <button type="button" className={inputMode === "text" ? "active" : ""} aria-pressed={inputMode === "text"} onClick={() => setInputMode("text")}>
            <FileText size={16} />直接粘贴文本
          </button>
        </div>
        {inputMode === "file" ? (
          <label
            className={`drop-zone ${dragging ? "dragging" : ""} ${file ? "has-file" : ""}`}
            onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={drop}
          >
            <input type="file" accept=".md,.txt,.pdf" onChange={(event: ChangeEvent<HTMLInputElement>) => selectFile(event.target.files?.[0])} />
            <span className="drop-icon">{file ? <Check size={22} /> : <FileUp size={22} />}</span>
            <span><strong>{file?.name ?? "选择或拖入素材文件"}</strong><small>{file ? `${(file.size / 1024).toFixed(1)} KB` : "MD / TXT / PDF · 最大 25 MB"}</small></span>
          </label>
        ) : (
          <label className={`paste-zone ${textContent.trim() ? "has-text" : ""}`}>
            <span><strong>素材正文</strong><small>纯文本 · 最大 25 MB</small></span>
            <textarea
              name="text_content"
              value={textContent}
              onChange={(event) => setTextContent(event.target.value)}
              rows={10}
              placeholder="在此粘贴已获授权或允许个人学习使用的正文内容…"
              required
            />
            <small>{textContent.length.toLocaleString("zh-CN")} 字符</small>
          </label>
        )}
        <div className="field-grid">
          <Field label="标题"><input name="title" required maxLength={300} /></Field>
          <Field label="来源平台"><input name="platform" required placeholder="小红书 / 抖音 / 书籍" /></Field>
          <Field label="原始链接"><input name="original_url" type="url" placeholder="https://" /></Field>
          <Field label="作者"><input name="author" /></Field>
          <Field label="发布日期">
            <input
              name="published_at"
              type="date"
              max={todayInputValue()}
              onInput={(event) => event.currentTarget.setCustomValidity("")}
              onInvalid={(event) => {
                const message = event.currentTarget.validity.rangeOverflow
                  ? "发布日期不能晚于今天。"
                  : "请输入有效的发布日期。";
                event.currentTarget.setCustomValidity(message);
              }}
            />
          </Field>
          <Field label="标签"><input name="tags" placeholder="硬拉, 技术, 臀腿" /></Field>
        </div>
        <Field label="版权与使用备注" wide><textarea name="copyright_note" rows={3} placeholder="素材授权范围或个人学习备注" /></Field>
        <div className="form-footer">
          <StatusLine tone={status.tone}>{status.text}</StatusLine>
          <button className="primary-button" disabled={(inputMode === "file" ? !file : !textContent.trim()) || status.tone === "working"}>
            {status.tone === "working" && <LoaderCircle className="spin" size={17} />}
            开始入库
          </button>
        </div>
      </form>
    </section>
  );
}

function Field({ label, wide, children }: { label: string; wide?: boolean; children: ReactNode }) {
  return <label className={`field ${wide ? "wide" : ""}`}><span>{label}</span>{children}</label>;
}

function StatusLine({ tone, children }: { tone: string; children: ReactNode }) {
  return <p className={`status-line ${tone}`}><span />{children}</p>;
}

function LibraryView({ onChange }: { onChange: () => Promise<void> }) {
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [workingId, setWorkingId] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const [total, setTotal] = useState(0);

  const load = async (targetPage = page) => {
    setLoading(true);
    setError("");
    try {
      const result = await api.documents(targetPage * LIBRARY_PAGE_SIZE, LIBRARY_PAGE_SIZE);
      setDocuments(result.items);
      setTotal(result.total);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "知识库加载失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(page); }, [page]);

  const visibleDocuments = useMemo(() => {
    const keyword = filter.trim().toLowerCase();
    if (!keyword) return documents;
    return documents.filter((item) => [item.title, item.platform, item.author, ...item.tags].filter(Boolean).join(" ").toLowerCase().includes(keyword));
  }, [documents, filter]);

  const reindex = async (id: string) => {
    setWorkingId(id);
    try {
      await api.reindex(id);
      await load();
      await onChange();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "重建索引失败");
    } finally {
      setWorkingId(null);
    }
  };

  return (
    <section className="content-view library-view">
      <div className="library-lead">
        <SectionLead index="04 / LIBRARY" title="知识库">
          检查素材状态、来源与索引版本，保持知识边界清晰。
        </SectionLead>
        <button className="quiet-button" onClick={() => void load(page)}><RefreshCw size={15} />刷新</button>
      </div>
      <div className="library-tools">
        <Search size={16} />
        <input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="筛选标题、来源、作者或标签" />
        <span>{visibleDocuments.length} / {total} ITEMS</span>
      </div>
      {error && <InlineError>{error}</InlineError>}
      <div className="document-table">
        <div className="table-head"><span>素材</span><span>来源</span><span>状态</span><span>创建时间</span><span /></div>
        {loading ? <LoadingLine /> : visibleDocuments.map((item) => (
          <div className="document-row" key={item.id}>
            <div className="document-title"><FileText size={17} /><span><strong>{item.title}</strong><small>{item.filename}</small></span></div>
            <div><strong>{item.platform}</strong><small>{item.author ?? "未记录作者"}</small></div>
            <span className={`status-badge ${item.status}`}><i />{statusLabel(item.status)}</span>
            <time>{new Date(item.created_at).toLocaleDateString("zh-CN")}</time>
            <button className="row-action" onClick={() => void reindex(item.id)} disabled={workingId === item.id} title="重建索引">
              <RefreshCw className={workingId === item.id ? "spin" : ""} size={15} />
            </button>
          </div>
        ))}
        {!loading && visibleDocuments.length === 0 && <EmptyLine>没有匹配的素材。</EmptyLine>}
      </div>
      <div className="library-pagination">
        <button
          className="quiet-button"
          disabled={loading || page === 0}
          onClick={() => setPage((value) => Math.max(0, value - 1))}
        >
          上一页
        </button>
        <span>
          第 {page + 1} / {Math.max(1, Math.ceil(total / LIBRARY_PAGE_SIZE))} 页
        </span>
        <button
          className="quiet-button"
          disabled={loading || (page + 1) * LIBRARY_PAGE_SIZE >= total}
          onClick={() => setPage((value) => value + 1)}
        >
          下一页
        </button>
      </div>
    </section>
  );
}

function statusLabel(status: DocumentItem["status"]): string {
  return { draft: "等待处理", processing: "处理中", published: "已发布", failed: "失败" }[status];
}

function LoadingLine() {
  return <div className="loading-line"><LoaderCircle className="spin" size={18} />正在读取知识库</div>;
}

function EmptyLine({ children }: { children: ReactNode }) {
  return <div className="empty-line"><Database size={20} strokeWidth={1.4} />{children}</div>;
}

function InlineError({ children }: { children: ReactNode }) {
  return <div className="inline-error"><Activity size={16} />{children}</div>;
}

export default App;
