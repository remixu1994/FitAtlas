# FitAtlas 技术开发文档

端到端的启动、入库状态机、远程 TEI、混合检索和 SSE 问答时序参见
[系统运行流程](Runtime_Workflow.md)；检索页面指标和召回质量分析参见
[检索调试指南](Retrieval_Debugging.md)；表关系、字段、索引和读写路径参见
[PostgreSQL 数据库设计](PostgreSQL_Design.md)。

## 1. 工程结构

```text
FitAtlas/
├── frontend/
│   ├── src/
│   │   ├── App.tsx            # 工作台页面与交互状态
│   │   ├── api.ts             # 类型化 REST/SSE 客户端
│   │   ├── types.ts           # 前端 API 类型
│   │   └── styles.css         # 响应式视觉系统
│   ├── package.json
│   └── vite.config.ts         # 开发代理与生产构建
├── src/fitatlas/
│   ├── api.py                 # REST、SSE 与统计接口
│   ├── config.py              # FITATLAS_* 环境配置
│   ├── database.py            # Async SQLAlchemy 会话
│   ├── models.py              # PostgreSQL ORM 模型
│   ├── schemas.py             # API I/O 类型
│   ├── evaluate.py            # 黄金集评测 CLI
│   ├── services/
│   │   ├── text.py            # 提取、清洗、分词、分块、别名
│   │   ├── providers.py       # Embedding/LLM/Reranker 边界
│   │   ├── ingestion.py       # 可恢复入库 worker
│   │   └── retrieval.py       # 向量、关键词与 RRF
│   └── frontend_dist/         # 构建产物挂载点，不提交产物
├── migrations/               # Alembic schema
├── tests/                    # 单元与 PostgreSQL 集成测试
├── eval/golden_questions.json
├── compose.yaml
└── Dockerfile
```

### 前端边界

React 工作台包含问答、检索调试、素材导入和知识库四个视图。`api.ts` 是唯一的网络访问入口，负责错误标准化、JSON 请求和增量 SSE 解析；UI 组件不直接拼接 API 响应。聊天引用保留 chunk、原链接、作者、页码和标题路径，检索页同时展示 vector、keyword 与 RRF 指标。

本地开发由 Vite 代理 API，生产环境通过多阶段 Docker 构建把 `frontend/dist` 复制到 `src/fitatlas/frontend_dist`。FastAPI 先注册 `/api`、`/health` 和 `/docs`，再把根路径挂载为静态工作台，因此前后端共享来源且无需额外配置 CORS。

前端验证命令：

```powershell
cd frontend
npm run typecheck
npm run build
```

## 2. 配置

配置由 `pydantic-settings` 读取，环境变量统一使用 `FITATLAS_` 前缀。敏感配置只放 `.env`，仓库提供 `.env.example`。

| 配置 | 默认值 | 含义 |
|---|---|---|
| `DATABASE_URL` | 本地 PostgreSQL URL | asyncpg 连接串 |
| `UPLOAD_DIR` | `data/uploads` | 原始素材目录 |
| `EMBEDDING_PROVIDER` | `local` | `local` 或 Hugging Face `tei` |
| `EMBEDDING_MODEL` | `BAAI/bge-m3` | 1024 维模型 |
| `EMBEDDING_DEVICE` | `cpu` | sentence-transformers 设备 |
| `EMBEDDING_BASE_URL` | 空 | TEI 根地址，例如 `http://nas:8088` |
| `EMBEDDING_API_KEY` | 空 | TEI 启用 API Key 时填写 |
| `EMBEDDING_TIMEOUT_SECONDS` | 120 | 单次 TEI HTTP 请求超时 |
| `EMBEDDING_DIMENSIONS` | 1024 | Provider 响应必须匹配的维度 |
| `EMBEDDING_BATCH_SIZE` | 8 | 本地编码或 TEI 请求的批大小，最大 32 |
| `LLM_BASE_URL/MODEL/API_KEY` | 空 | OpenAI-compatible Chat API |
| `INGESTION_API_KEY` | 空 | AI Markdown 入库接口的 Bearer Key；未配置时接口不可用 |
| `VECTOR_CANDIDATES` | 20 | 向量候选数量 |
| `KEYWORD_CANDIDATES` | 20 | 关键词候选数量 |
| `CONTEXT_LIMIT` | 8 | 送入问答的片段数 |
| `MIN_VECTOR_SIMILARITY` | 0.40 | 过滤低相关向量结果的最低 cosine similarity |
| `CHUNK_TOKENS` | 400 | 近似目标分块大小 |
| `CHUNK_OVERLAP_TOKENS` | 60 | 相邻重叠大小 |

## 3. 数据模型与约束

### ER 图（当前 Schema）

下图对应 `public` Schema 与 Alembic 修订 `0002_ai_ingestion_api`，以
`src/fitatlas/models.py` 为模型真源。图中的表名和字段名与 PostgreSQL 实际定义保持一致。

```mermaid
erDiagram
    sources ||--o{ documents : "提供素材来源"
    documents ||--o{ chunks : "拆分为"
    documents ||--o{ ingestion_jobs : "产生入库任务"
    documents |o--o{ ingestion_requests : "对应 AI 请求"
    ingestion_jobs |o--o{ ingestion_requests : "由请求触发"
    documents ||--o{ document_terms : "关联分类词"
    taxonomy_terms ||--o{ document_terms : "被文档引用"
    conversations ||--o{ messages : "包含"

    sources {
        uuid id PK
        varchar platform
        text original_url
        varchar author
        date published_at
        text copyright_note
        timestamptz created_at
    }

    documents {
        uuid id PK
        uuid source_id FK
        varchar title
        varchar language
        varchar filename
        varchar media_type
        text storage_path
        varchar sha256 UK
        varchar external_system
        varchar external_id
        varchar content_format
        jsonb producer
        jsonb provenance
        text extracted_text
        document_status status
        jsonb tags
        varchar embedding_model
        varchar chunk_version
        timestamptz created_at
        timestamptz updated_at
    }

    chunks {
        uuid id PK
        uuid document_id FK
        integer ordinal
        text content
        jsonb heading_path
        integer page_number
        varchar start_time
        varchar end_time
        integer token_count
        vector embedding "1024 dimensions"
        text search_text
        tsvector search_vector "generated column"
        timestamptz created_at
    }

    ingestion_jobs {
        uuid id PK
        uuid document_id FK
        job_status status
        varchar stage
        text error
        integer attempts
        timestamptz created_at
        timestamptz started_at
        timestamptz finished_at
    }

    ingestion_requests {
        uuid id PK
        varchar idempotency_key UK
        varchar request_hash
        uuid document_id FK
        uuid job_id FK
        integer response_status
        jsonb response_body
        timestamptz created_at
    }

    taxonomy_terms {
        uuid id PK
        varchar kind
        varchar canonical_name
        jsonb aliases
    }

    document_terms {
        uuid document_id PK, FK
        uuid term_id PK, FK
    }

    conversations {
        uuid id PK
        varchar title
        timestamptz created_at
    }

    messages {
        uuid id PK
        uuid conversation_id FK
        varchar role
        text content
        jsonb citations
        timestamptz created_at
    }
```

关键关系与约束：

- 每个 `documents` 必须归属一个 `sources`；来源被文档引用时禁止删除（`ON DELETE RESTRICT`）。
- 删除文档会级联删除其 `chunks`、`ingestion_jobs` 和 `document_terms` 关联，但不会删除来源。
- 删除会话会级联删除其 `messages`；消息中的 `citations` 保存回答生成时的引用快照。
- `document_terms` 使用 `(document_id, term_id)` 复合主键，将文档与分类词连接为多对多关系。
- `documents.sha256` 具有唯一约束，用于阻止同一素材内容被重复导入。
- `documents(external_system, external_id)` 唯一标识 AI 调用方的一份外部文档；
  `ingestion_requests.idempotency_key` 唯一标识一次可安全重试的请求。
- `chunks.embedding` 是 1024 维 pgvector 向量并建立 HNSW cosine 索引；`search_vector` 由 `search_text` 自动生成并建立 GIN 索引。

### 状态

`Document.status`：

```text
draft → processing → published
                    ↘ failed
```

`IngestionJob.status`：

```text
queued → running → succeeded
               ↘ failed
```

`stage` 提供更细粒度的 `queued/extracting/chunking/embedding/indexing/published/failed`。进程启动时，遗留的 running 任务重置为 queued。worker 用 `FOR UPDATE SKIP LOCKED` 领取任务，为未来拆分 worker 保留基本并发安全。

### 溯源

回答返回 `Citation`，字段包括：

- `chunk_id`、`document_id`；
- 标题、平台、作者、原链接；
- PDF 页码、Markdown 标题路径；
- 预留字幕开始和结束时间。

消息表保存当次引用快照，即使来源元数据以后修改，也能审计回答当时使用的证据。

### 向量版本

`chunks.embedding` 固定 `vector(1024)`；`documents.embedding_model` 与 `chunk_version` 标记来源。更换不同维度模型不是配置变更，而是 schema 迁移：创建新向量列或修改维度、删除旧 HNSW、重新入库、重建索引。

## 4. 入库实现

### 校验和存储

API 只允许 `.md/.txt/.pdf`，默认最大 25 MB。文件先读入并计算 SHA-256，数据库唯一索引阻止重复内容。服务端生成 UUID 目录并清理文件名，客户端路径不会直接参与目标路径拼接。

如果保存文件成功但数据库提交失败，当前版本可能留下孤立文件；维护任务可以按 `documents.storage_path` 定期清理未引用目录。不要在请求失败时自动递归删除未经再次验证的路径。

### 提取与分块

- TXT：UTF-8/UTF-8 BOM；其他编码需在导入前转换。
- Markdown：识别 `#` 到 `######`，每个 chunk 保存完整标题路径。
- PDF：使用 pypdf 按页提取，扫描图片不会自动 OCR。
- 清洗：统一换行、压缩空格和多余空行、删除 NUL。
- 分块：按段落累积到约 400 个中英文近似 token，按完整段落保留约 60 token 重叠。

这里的 token 计数用于稳定切块而非精确计算模型上下文；它把单个汉字与连续英文词视为 token。未来若需要严格上下文预算，可替换为模型 tokenizer，但必须更新 `CHUNK_VERSION`。

### 中文关键词索引

`tokenize_for_search` 执行：查询别名扩展 → jieba 分词 → 英文/数字补充 → 去重。worker 将标题、标签、标题路径和正文组合后分词，写入 `search_text/search_vector`。查询通过 `to_tsquery('simple', token1 | token2 ...)` 召回。

生产增强时应对 tsquery token 做长度和数量上限；当前查询总长已由 Pydantic 限制为 1000 字符。

## 5. 检索算法

1. `normalize_query` 扩展动作别名。
2. BGE-M3 生成归一化查询向量。
3. HNSW cosine distance 召回相似度不低于 0.40 的前 20 个已发布 chunk。
4. PostgreSQL GIN 关键词索引召回前 20 个。
5. 使用 RRF 合并：

   ```text
   score(d) = Σ 1 / (60 + rank_i(d))
   ```

6. 返回前 8 个，并按最终顺序生成 `S1…S8` 引用标识。

RRF 使用排名，不直接混合 cosine distance 与 `ts_rank_cd`。调参必须在黄金集上进行；不得仅根据几个演示问题修改权重。

`RerankerProvider` 已定义但第一版使用 identity 行为。引入重排时应只重排 RRF 的有限候选，并记录重排前后 Recall、MRR 和延迟。

## 6. 问答与 SSE

`POST /api/v1/chat` 先完成检索，再立即返回 SSE：

| event | data |
|---|---|
| `meta` | conversation ID、全部 citation、安全提示标志 |
| `token` | 增量回答文本 |
| `error` | 上游 LLM 错误 |
| `done` | 流完成 |

系统提示要求仅依据上下文、用 `[S1]` 引用、证据不足时拒答、不得宣称医疗诊断。temperature 固定为 0.1。

没有配置 LLM 时，服务把 Top 3 片段作为带引用的降级回答。检索为空时返回明确的无证据消息，不调用 LLM。

注意：SSE 在客户端断开后，上游调用的取消与消息持久化仍可进一步加强。生产公网场景还需请求超时、速率限制和代理禁用缓冲。

## 7. API 契约

面向 AI 自动整理程序的 Markdown 入库契约、metadata schema、幂等/更新语义、错误码
和完整调用示例参见 [AI Markdown 入库 API](AI_Ingestion_API.md)。

### 上传文档

```http
POST /api/v1/documents
Content-Type: multipart/form-data
```

必填：`title`、`platform`，以及 `file` 或 `text_content` 二选一。`file` 支持 Markdown、TXT 和文本型 PDF；`text_content` 会作为 UTF-8 TXT 原始素材保存。可选：`original_url`、`author`、`published_at`、`language`、逗号分隔的 `tags`、`copyright_note`。

成功返回 `202`：

```json
{"document_id":"uuid","job_id":"uuid","status":"queued"}
```

可能错误：`409` 重复内容、`413` 超限、`415` 类型不支持、`422` 字段错误。

### 分页查询文档

```http
GET /api/v1/documents?offset=0&limit=50
```

`offset` 最小为 0；`limit` 范围为 1–100。返回：

```json
{
  "items": [],
  "total": 125,
  "limit": 50,
  "offset": 0
}
```

工作台使用该契约提供上一页/下一页，不再静默隐藏第 100 份之后的文档。

### 查询任务

```http
GET /api/v1/ingestion-jobs/{job_id}
```

返回状态、阶段、尝试次数、错误和时间戳。

### 工作台统计

```http
GET /api/v1/stats
```

返回文档总数、已发布文档数和知识片段数，供 React 工作台侧栏展示。

### 检索

```http
POST /api/v1/search
Content-Type: application/json

{"query":"RDL 为什么腰疼？","limit":8}
```

每个结果包含正文、RRF 分数、向量/关键词排名和完整 Citation。

### 问答

```http
POST /api/v1/chat
Accept: text/event-stream
Content-Type: application/json

{"query":"RDL 为什么腰疼？","conversation_id":null}
```

### 重建索引

```http
POST /api/v1/documents/{document_id}/reindex
```

如果已有 queued/running 任务则返回该任务，否则创建新任务并返回 `202`。

全部文档重建：

```http
POST /api/v1/reindex
```

接口跳过已有活动任务的文档，并返回本次创建的所有 job ID。批量重建会占用较长 CPU 时间，应在 NAS 低峰期执行。

## 8. Provider 扩展

### EmbeddingProvider

实现必须返回与数据库维度一致的 `list[list[float]]`，并暴露稳定的 `model_name`。文档与查询必须使用同一模型和归一化策略。

当前有两种实现：

- `LocalBgeM3Provider` 在 FastAPI 进程内懒加载 sentence-transformers 模型。
- `TeiEmbeddingProvider` 调用 Hugging Face Text Embeddings Inference 的 `POST /embed`，
  请求体为 `{"inputs": ["..."]}`。它按配置拆批，并校验数量、维度、有限数值和非零范数，
  最后统一执行 L2 归一化。

选择远程服务时只改变 Provider，入库 Worker、检索、前端和数据库契约不变。TEI 的模型、revision、
pooling 与 FitAtlas 的 `EMBEDDING_MODEL` 应作为一个版本整体记录；改变其中任何一项都要重建已有
文档索引。

### ChatModelProvider

实现接收 OpenAI 角色消息并异步输出 token。新增供应商时应在 provider 内转换协议，不把供应商字段泄漏到 API 或检索层。

### RerankerProvider

输入查询和 passage，输出 passage 的索引顺序。未来实现还应返回分数并在检索调试 API 中显示。

## 9. 数据库迁移

```bash
alembic revision --autogenerate -m "describe change"
alembic upgrade head
alembic downgrade -1
```

初始迁移创建 pgvector 扩展和所有表。生产迁移必须先备份，并避免在高峰期直接重建大型 HNSW 索引。

## 10. 测试与评测

```bash
uv run pytest
uv run pytest --cov=fitatlas --cov-report=term-missing
uv run ruff check .
```

PostgreSQL 集成测试默认跳过。启动并迁移测试数据库后设置：

```dotenv
FITATLAS_TEST_DATABASE_URL=postgresql+asyncpg://fitatlas:password@localhost:5432/fitatlas_test
```

黄金集评测：

```bash
uv run fitatlas-eval --api-url http://localhost:8000 --dataset eval/golden_questions.json
```

当前黄金集是检索框架，必须先导入能覆盖其主题的已授权资料，再把每条 `expected_terms` 校正为语料真实术语。CLI 报告 Top-5 中是否出现至少一个预期术语，退出码在 80% 以下为 1，便于后续接入 CI。

新增功能至少覆盖：

- 文本清洗、别名、中文分词和分块边界；
- SHA-256 去重和路径安全；
- RRF 排名与引用顺序；
- worker 失败恢复、原子重建和状态转换；
- PDF 页码、标题路径与引用映射；
- 无证据、无 LLM、LLM 失败和医疗提示。

## 11. 调试顺序

1. `/health/ready` 确认数据库。
2. 查询 `ingestion_jobs.stage/error` 定位入库步骤。
3. 检索调试页检查 vector rank 与 keyword rank。
4. 确认文档记录的 `embedding_model/chunk_version` 与当前配置一致。
5. 最后才检查 LLM；生成问题不能通过扩大候选数量掩盖。

## 12. 已知限制与下一步

- 第一版应用内 worker 只面向单实例。
- 别名词表在代码中，下一步可迁移到 `taxonomy_terms` 并提供管理 UI。
- 不支持 OCR、字幕时间码解析、删除 API 和孤立文件清理。
- 没有认证，不应直接暴露公网。
- 评测当前侧重检索；后续增加 Citation precision、faithfulness 和人工答案评分。
- 只有在性能基线证明需要时，才拆 worker、加入 reranker 或迁移 Qdrant。
