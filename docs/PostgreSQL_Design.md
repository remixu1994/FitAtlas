# FitAtlas PostgreSQL 数据库设计

## 1. 设计目标

FitAtlas 使用 PostgreSQL 17 同时承载：

- 素材来源和文档元数据；
- 文档提取正文和知识片段；
- pgvector 语义向量；
- PostgreSQL 全文关键词索引；
- 异步入库任务状态；
- 分类词表；
- 聊天会话、消息和引用。

原始 Markdown、TXT 和 PDF 文件保存在文件系统，数据库只保存其相对路径。BGE-M3
推理运行在独立的 TEI 服务中，PostgreSQL 不负责生成向量，只负责保存和检索向量。

核心数据关系是：

```text
来源 sources
    ↓
文档 documents
    ↓
片段 chunks
```

RAG 检索的最小单位是 `chunks`，不是整份 `documents`。

## 2. 扩展与迁移

初始 Alembic 迁移首先启用 pgvector：

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

然后根据 SQLAlchemy Metadata 创建表、外键和索引。当前只有一个初始迁移：

```text
migrations/versions/0001_initial.py
```

迁移命令：

```powershell
.\.venv\Scripts\alembic.exe upgrade head
```

当前向量列固定为：

```sql
vector(1024)
```

因此更换不同维度的 Embedding 模型不仅需要重建数据，还需要数据库迁移和向量索引重建。

## 3. ER 关系图

```mermaid
erDiagram
    SOURCES ||--o{ DOCUMENTS : "提供来源"
    DOCUMENTS ||--o{ CHUNKS : "拆分"
    DOCUMENTS ||--o{ INGESTION_JOBS : "处理和重建"
    DOCUMENTS ||--o{ DOCUMENT_TERMS : "关联"
    TAXONOMY_TERMS ||--o{ DOCUMENT_TERMS : "关联"
    CONVERSATIONS ||--o{ MESSAGES : "包含"

    SOURCES {
        uuid id PK
        varchar platform
        text original_url
        varchar author
        date published_at
        text copyright_note
        timestamptz created_at
    }

    DOCUMENTS {
        uuid id PK
        uuid source_id FK
        varchar title
        varchar language
        varchar filename
        varchar media_type
        text storage_path
        varchar sha256 UK
        text extracted_text
        document_status status
        jsonb tags
        varchar embedding_model
        varchar chunk_version
        timestamptz created_at
        timestamptz updated_at
    }

    CHUNKS {
        uuid id PK
        uuid document_id FK
        integer ordinal
        text content
        jsonb heading_path
        integer page_number
        varchar start_time
        varchar end_time
        integer token_count
        vector embedding
        text search_text
        tsvector search_vector
        timestamptz created_at
    }

    INGESTION_JOBS {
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

    TAXONOMY_TERMS {
        uuid id PK
        varchar kind
        varchar canonical_name
        jsonb aliases
    }

    DOCUMENT_TERMS {
        uuid document_id PK,FK
        uuid term_id PK,FK
    }

    CONVERSATIONS {
        uuid id PK
        varchar title
        timestamptz created_at
    }

    MESSAGES {
        uuid id PK
        uuid conversation_id FK
        varchar role
        text content
        jsonb citations
        timestamptz created_at
    }
```

## 4. 表的职责分区

可以将当前 Schema 分成四个区域：

```text
知识来源
sources → documents → chunks

处理调度
documents → ingestion_jobs

结构化分类
documents ↔ taxonomy_terms

聊天历史
conversations → messages
```

其中 RAG 最核心的是：

```text
documents
    ↓ 一对多
chunks
    ├── content：提供给 LLM 的原始证据
    ├── embedding：语义检索
    ├── search_vector：关键词检索
    └── heading_path/page_number：引用定位
```

## 5. sources：素材来源

`sources` 记录素材来自哪里，不保存正文。

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | UUID | 主键 |
| `platform` | varchar(50) | 书籍、小红书、抖音、个人整理等 |
| `original_url` | text | 原始页面链接 |
| `author` | varchar(200) | 作者 |
| `published_at` | date | 原始发布日期 |
| `copyright_note` | text | 授权和使用范围 |
| `created_at` | timestamptz | 记录创建时间 |

示例：

```text
id             = source-001
platform       = 书籍
original_url   = null
author         = 张三
published_at   = 2025-01-01
copyright_note = 仅供个人学习
```

引用回答时，系统从这里取得来源平台、链接、作者和版权信息。

关系：

```text
一个 source 可以对应多份 documents
```

当前上传 API 通常会为每一份新素材创建一条新的 source。

索引：

```text
platform
```

删除规则：

```text
sources ← documents.source_id
ON DELETE RESTRICT
```

只要仍有文档引用来源，就不能删除该来源，避免文档失去溯源信息。

## 6. documents：完整文档

`documents` 表示一份完整的上传素材。

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | UUID | 主键 |
| `source_id` | UUID | 来源外键 |
| `title` | varchar(300) | 文档标题 |
| `language` | varchar(20) | 默认 `zh-CN` |
| `filename` | varchar(300) | 原始文件名 |
| `media_type` | varchar(100) | MIME 类型 |
| `storage_path` | text | 原始文件相对路径 |
| `sha256` | varchar(64) | 内容哈希，唯一 |
| `external_system` | varchar(100) | AI 入库调用方系统名，可空 |
| `external_id` | varchar(200) | 文档在调用方中的稳定 ID，可空 |
| `content_format` | varchar(30) | 规范化内容格式，默认 `markdown` |
| `producer` | JSONB | 整理程序名称、版本和模型 |
| `provenance` | JSONB | AI 转换方式与复核备注 |
| `extracted_text` | text | 完整提取正文 |
| `status` | enum | 文档生命周期 |
| `tags` | JSONB | 标签数组 |
| `embedding_model` | varchar(200) | 索引使用的模型 |
| `chunk_version` | varchar(30) | 分块策略版本 |
| `created_at` | timestamptz | 创建时间 |
| `updated_at` | timestamptz | 更新时间 |

示例：

```text
id              = document-001
source_id       = source-001
title           = 胸部训练
language        = zh-CN
filename        = 胸部训练.md
storage_path    = document-001/胸部训练.md
sha256          = 文件内容哈希
external_system = fitatlas-ai-curator
external_id     = xiaohongshu:note-123
status          = published
tags            = ["胸部训练", "卧推", "肩部安全"]
embedding_model = BAAI/bge-m3
chunk_version   = heading-v1
```

### 6.1 文件存储

数据库不保存原始文件二进制，只保存 `storage_path`：

```text
data/uploads/{document_id}/{filename}
```

`extracted_text` 保存从文件提取的完整正文，用于查看、调试和重新索引。

### 6.2 SHA-256 去重

`sha256` 有唯一约束和索引：

```text
相同原始字节再次上传
→ 命中 documents.sha256
→ API 返回 409
```

### 6.3 文档状态

```text
draft
processing
published
failed
```

只有：

```text
status = published
```

的文档片段才能参与检索。

### 6.4 索引

```text
source_id
sha256（唯一）
status
(external_system, external_id)（唯一；人工上传的空值不受影响）
```

## 7. chunks：知识片段

`chunks` 是当前 RAG 检索的中心表。一份文档会拆成多条 chunk：

```text
胸部训练.md
├── chunk 0：胸肌主要功能
├── chunk 1：卧推身体稳定
├── chunk 2：肩胛骨后缩下沉
├── chunk 3：卧推握距
└── chunk 4：上斜卧推角度
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | UUID | 主键 |
| `document_id` | UUID | 所属文档 |
| `ordinal` | integer | 文档内顺序 |
| `content` | text | 片段正文 |
| `heading_path` | JSONB | Markdown 标题路径 |
| `page_number` | integer | PDF 页码 |
| `start_time` | varchar(30) | 可选字幕开始时间 |
| `end_time` | varchar(30) | 可选字幕结束时间 |
| `token_count` | integer | 近似 token 数 |
| `embedding` | vector(1024) | BGE-M3 向量 |
| `search_text` | text | 应用层分词结果 |
| `search_vector` | tsvector | PostgreSQL 关键词索引列 |
| `created_at` | timestamptz | 创建时间 |

示例：

```text
id           = chunk-003
document_id  = document-001
ordinal      = 3
content      = 下降到底时，肘部约保持45～70°……
heading_path = ["卧推动作流程", "Step 3：握距"]
token_count  = 83
embedding    = [1024个浮点数]
search_text  = 胸部 训练 卧推 握距 肘部 45 70
```

### 7.1 为什么向量存储在 chunks

如果整份文档只生成一个向量，系统只能找到“胸部训练”整篇文档，不能精确定位“上斜卧推角度”。

拆分后：

```text
查询向量
→ 与每个 chunk 向量比较
→ 找到包含具体答案的片段
```

所以一份文档对应多个向量。

### 7.2 embedding：语义向量

字段：

```sql
embedding vector(1024)
```

入库时由 NAS 上的 BGE-M3 TEI 生成。

检索时，查询文本也先通过同一模型生成 1024 维查询向量，然后执行 cosine distance：

```sql
SELECT
    chunks.*,
    chunks.embedding <=> :query_vector AS distance
FROM chunks
ORDER BY distance;
```

`<=>` 是 pgvector cosine distance 运算符。

### 7.3 search_text 与 search_vector

Python 将以下内容组合并使用 jieba 分词：

```text
文档标题
+ 文档标签
+ Markdown 标题路径
+ chunk 正文
```

结果写入：

```text
search_text
```

PostgreSQL 使用计算列自动生成：

```sql
to_tsvector('simple', search_text)
```

保存为：

```text
search_vector
```

中文先在应用层分词，是因为 PostgreSQL `simple` 配置不会自动完成合适的中文分词。

### 7.4 索引

向量 HNSW 索引：

```text
ix_chunks_embedding_hnsw
USING hnsw
embedding vector_cosine_ops
```

用于快速寻找 cosine distance 最小的候选。

关键词 GIN 索引：

```text
ix_chunks_search_vector_gin
USING gin
search_vector
```

用于全文关键词召回。

普通外键索引：

```text
document_id
```

### 7.5 删除规则

```text
documents → chunks
ON DELETE CASCADE
```

删除文档时，其所有 chunks 一并删除。

## 8. ingestion_jobs：入库任务

文档和任务分开建模：

- `documents` 表示素材本身；
- `ingestion_jobs` 表示某一次处理或重建过程。

一份文档可以拥有多条历史任务：

```text
第一次上传
第二次重新索引
第三次更换模型后的重建
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | UUID | 主键 |
| `document_id` | UUID | 所属文档 |
| `status` | enum | 任务状态 |
| `stage` | varchar(50) | 当前处理阶段 |
| `error` | text | 错误摘要 |
| `attempts` | integer | 领取次数 |
| `created_at` | timestamptz | 创建时间 |
| `started_at` | timestamptz | 开始时间 |
| `finished_at` | timestamptz | 完成时间 |

任务状态：

```text
queued
running
succeeded
failed
```

阶段：

```text
queued
extracting
chunking
embedding
indexing
published
failed
```

`document.status` 回答“文档当前是否可用”，`job.status/stage` 回答“这一次处理运行到了哪里”。

索引：

```text
document_id
status
```

删除文档时，相关任务通过 `ON DELETE CASCADE` 删除。

## 9. ingestion_requests：AI 请求幂等记录

`ingestion_requests` 保存 `POST /api/v1/ingestions` 已接受请求的稳定响应，用于处理客户端
超时重试。它不是入库任务表：一个请求记录指向一次返回结果，一个 `ingestion_jobs`
记录代表后台处理过程。

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | UUID | 请求 ID，同时返回为 `request_id` |
| `idempotency_key` | varchar(200) | 调用方提供的幂等键，唯一 |
| `request_hash` | varchar(64) | Markdown 原始字节和规范化 metadata 的联合摘要 |
| `document_id` | UUID | 对应文档；文档删除后置空 |
| `job_id` | UUID | 对应任务；任务删除后置空 |
| `response_status` | integer | 首次请求的 HTTP 状态 |
| `response_body` | JSONB | 首次响应体，用于原样重放 |
| `created_at` | timestamptz | 首次接受时间 |

相同 `Idempotency-Key` 和相同 `request_hash` 会重放已保存响应；相同键对应不同摘要会
返回 `409`。完整语义参见 [AI Markdown 入库 API](AI_Ingestion_API.md)。

## 10. taxonomy_terms 与 document_terms

`taxonomy_terms` 用于结构化健身术语：

```text
kind           = exercise
canonical_name = 罗马尼亚硬拉
aliases        = ["RDL", "Romanian Deadlift"]
```

也可以表达：

```text
kind           = muscle
canonical_name = 胸大肌
aliases        = ["胸肌", "Pectoralis Major"]
```

`document_terms` 是多对多关联表：

```text
document_id | term_id
```

关系：

```text
一份文档可以关联多个术语
一个术语可以关联多份文档
```

两个字段共同构成复合主键，避免重复关联。删除文档或术语时，关联行通过
`ON DELETE CASCADE` 删除。

当前第一版已建立表结构，但入库和检索尚未充分使用它。现有动作别名主要保存在 Python
的 `ALIASES` 中。

## 10. conversations 与 messages

`conversations` 保存聊天会话：

```text
id    = conversation-001
title = 卧推肩部不适
```

`messages` 保存会话中的用户和助手消息：

```text
user      → 卧推时肩膀疼怎么办？
assistant → 根据资料……[S1]
```

`messages.citations` 使用 JSONB 保存当次回答引用：

```json
[
  {
    "id": "S1",
    "chunk_id": "...",
    "document_id": "...",
    "title": "胸部训练",
    "platform": "书籍"
  }
]
```

这样历史回答可以回溯到当时使用的知识片段。

索引：

```text
messages.conversation_id
```

删除会话时，消息通过 `ON DELETE CASCADE` 删除。

## 11. 一次素材上传写入哪些表

上传接口首先写入：

```text
sources          1 行
documents        1 行
ingestion_jobs   1 行
```

此时还没有 chunks：

```text
document.status = draft
job.status       = queued
job.stage        = queued
```

Worker 完成提取、分块和 Embedding 后写入：

```text
chunks           N 行
documents        更新状态、模型版本、分块版本
ingestion_jobs   更新为成功
```

```mermaid
sequenceDiagram
    participant API as 上传 API
    participant DB as PostgreSQL
    participant W as Worker
    participant T as NAS TEI

    API->>DB: INSERT sources
    API->>DB: INSERT documents
    API->>DB: INSERT ingestion_jobs
    DB-->>API: commit

    W->>DB: 领取 queued job
    W->>DB: document = processing
    W->>T: 为 N 个 chunks 生成向量
    T-->>W: N 个 1024 维向量
    W->>DB: DELETE 旧 chunks
    W->>DB: INSERT N 条新 chunks
    W->>DB: document = published
    W->>DB: job = succeeded
    DB-->>W: 原子 commit
```

删除旧 chunks、写入新 chunks 和发布文档在同一事务中完成。数据库写入失败时事务回滚，不提交半份索引。

## 12. 一次检索读取哪些表

查询流程：

```mermaid
sequenceDiagram
    participant API as FastAPI
    participant DB as PostgreSQL
    participant T as NAS TEI

    API->>DB: 检查是否存在 published chunks
    DB-->>API: 数量
    API->>T: 查询文本生成向量
    T-->>API: 1024 维向量
    API->>DB: chunks.embedding cosine 查询
    DB-->>API: 向量候选
    API->>DB: chunks.search_vector 关键词查询
    DB-->>API: 关键词候选
    API->>API: RRF 融合
```

### 12.1 published chunk 检查

当前代码：

```python
published_count = await session.scalar(
    select(func.count())
    .select_from(Chunk)
    .join(Document)
    .where(Document.status == DocumentStatus.published)
)
```

对应 SQL 概念：

```sql
SELECT count(*)
FROM chunks
JOIN documents
    ON documents.id = chunks.document_id
WHERE documents.status = 'published';
```

它只返回一个数字，不会把正文和向量传输到应用。不过 PostgreSQL 内部需要统计全部符合条件的
chunk。

这一步只是为了在空知识库时避免无意义调用 TEI，不是 pgvector 的硬性要求。由于业务只关心
“是否存在”，后续应考虑优化为：

```sql
SELECT EXISTS (
    SELECT 1
    FROM chunks
    JOIN documents
        ON documents.id = chunks.document_id
    WHERE documents.status = 'published'
);
```

### 12.2 向量检索

读取：

```text
chunks.embedding
chunks.document_id
documents.status
```

按 cosine distance 返回最多 `FITATLAS_VECTOR_CANDIDATES` 条候选。

### 12.3 关键词检索

读取：

```text
chunks.search_vector
chunks.document_id
documents.status
```

按 `ts_rank_cd` 返回最多 `FITATLAS_KEYWORD_CANDIDATES` 条候选。

### 12.4 引用映射

通过关系加载：

```text
chunks
→ documents
→ sources
```

最终返回：

- 片段正文；
- 文档标题；
- 来源平台；
- 作者；
- 原始链接；
- 页码；
- 标题路径；
- 字幕时间码。

## 13. 索引汇总

| 表 | 索引 | 目的 |
|---|---|---|
| `sources` | `platform` | 按来源平台过滤 |
| `documents` | `source_id` | 来源关联 |
| `documents` | `sha256` 唯一 | 内容去重 |
| `documents` | `status` | 过滤可检索文档 |
| `chunks` | `document_id` | 文档关联 |
| `chunks` | HNSW `embedding` | cosine 向量近邻 |
| `chunks` | GIN `search_vector` | 关键词全文检索 |
| `ingestion_jobs` | `document_id` | 文档任务历史 |
| `ingestion_jobs` | `status` | Worker 领取 queued 任务 |
| `taxonomy_terms` | `kind` | 术语类型 |
| `taxonomy_terms` | `canonical_name` | 规范术语查找 |
| `messages` | `conversation_id` | 会话消息查询 |

## 14. 外键与删除规则

| 父表 | 子表 | 删除行为 |
|---|---|---|
| `sources` | `documents` | `RESTRICT`，有文档时不能删来源 |
| `documents` | `chunks` | `CASCADE` |
| `documents` | `ingestion_jobs` | `CASCADE` |
| `documents` | `document_terms` | `CASCADE` |
| `taxonomy_terms` | `document_terms` | `CASCADE` |
| `conversations` | `messages` | `CASCADE` |

## 15. 当前设计边界

- PostgreSQL 是当前唯一业务数据库和向量数据库。
- 向量维度固定为 1024。
- 只有 published 文档参与检索。
- 原始文件不存入数据库。
- 中文分词在 Python 应用层完成。
- HNSW 负责语义近邻，GIN 负责关键词召回。
- taxonomy 表已经建立，但尚未进入主要检索路径。
- 第一版没有用户、权限和多租户隔离字段。
- 当前没有软删除字段和文档删除 API。
- `count(*)` 空库预检查仍可优化为 `EXISTS`。
- 模型、revision、pooling 或分块版本变化后必须重建索引。

## 16. 关键实现位置

| 内容 | 文件 |
|---|---|
| SQLAlchemy ORM 模型 | `src/fitatlas/models.py` |
| 初始 Alembic 迁移 | `migrations/versions/0001_initial.py` |
| 数据库 Engine 与 Session | `src/fitatlas/database.py` |
| 上传和聊天数据写入 | `src/fitatlas/api.py` |
| Worker 入库事务 | `src/fitatlas/services/ingestion.py` |
| 向量、关键词和 RRF 查询 | `src/fitatlas/services/retrieval.py` |
| 文本清洗与中文分词 | `src/fitatlas/services/text.py` |
