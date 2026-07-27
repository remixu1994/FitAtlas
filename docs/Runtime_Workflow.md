# FitAtlas 系统运行流程

## 1. 文档目的

本文描述 FitAtlas 从应用启动、素材上传、异步入库、远程 Embedding、混合检索到流式问答的完整运行流程，并说明状态持久化、事务边界、失败处理和重启恢复机制。

当前运行拓扑：

```mermaid
flowchart LR
    Browser["React / TypeScript 工作台<br/>localhost:5173"] --> API["FastAPI<br/>localhost:8000"]
    API --> DB[("PostgreSQL 17 + pgvector<br/>NAS 192.168.31.13:5434")]
    API --> Files[("原始素材目录")]
    API --> TEI["Hugging Face TEI + BGE-M3<br/>NAS 192.168.31.13:8088"]
    API -.可选.-> LLM["OpenAI-compatible LLM"]
```

- React 前端只访问 FastAPI，不直接连接 PostgreSQL、TEI 或 LLM。
- FastAPI 负责 API、入库调度、检索编排、提示词和引用映射。
- PostgreSQL 同时保存业务数据、关键词索引和 1024 维向量。
- TEI 只负责将文本转换为 BGE-M3 向量，不访问 FitAtlas 数据库。
- 未配置 LLM 时，上传和检索仍然可用，聊天返回最相关的原始片段。

## 2. 应用启动流程

FastAPI 进入 lifespan 时按顺序执行：

1. 读取 `.env` 中的 `FITATLAS_*` 配置。
2. 创建原始素材目录。
3. 根据 `FITATLAS_EMBEDDING_PROVIDER` 创建 Embedding Provider。
4. 使用同一个 Provider 创建入库 Worker 和检索服务。
5. 恢复上次异常退出时遗留的运行任务。
6. 启动单进程后台入库循环。
7. 开始提供 `/api`、`/health`、`/docs` 和前端静态资源。

当前远程 Embedding 配置示例：

```dotenv
FITATLAS_EMBEDDING_PROVIDER=tei
FITATLAS_EMBEDDING_MODEL=BAAI/bge-m3
FITATLAS_EMBEDDING_BASE_URL=http://192.168.31.13:8088
FITATLAS_EMBEDDING_TIMEOUT_SECONDS=120
FITATLAS_EMBEDDING_DIMENSIONS=1024
FITATLAS_EMBEDDING_BATCH_SIZE=8
```

健康检查分为：

```text
GET /health/live   # 进程是否存活
GET /health/ready  # PostgreSQL 是否可用
```

`ready` 当前不主动调用 TEI，因此数据库正常但 TEI 暂时不可用时，`ready` 仍可能返回成功；真正的 TEI 错误会在入库或查询生成向量时暴露。

## 3. 素材上传流程

表关系、字段、索引和外键删除规则参见
[PostgreSQL 数据库设计](PostgreSQL_Design.md)。

### 3.1 前端输入

素材导入页面支持两种互斥方式：

- 上传 `.md`、`.txt` 或可提取文本的 `.pdf`；
- 直接粘贴正文。

来源元数据包括：

| 字段 | 必填 | 用途 |
|---|---:|---|
| 标题 | 是 | 检索、引用和素材管理 |
| 来源平台 | 是 | 来源追溯 |
| 原始链接 | 否 | 从引用返回原页面 |
| 作者 | 否 | 来源追溯 |
| 发布日期 | 否 | 来源信息 |
| 语言 | 默认 `zh-CN` | 文档元数据 |
| 标签 | 否 | 关键词召回和筛选 |
| 版权备注 | 否 | 记录授权与使用范围 |

结构化正文建议保存为 Markdown 文件上传。直接粘贴的正文按 TXT 保存，不解析 Markdown 标题路径。

### 3.2 API 接收

前端提交：

```http
POST /api/v1/documents
Content-Type: multipart/form-data
```

API 执行：

1. 确认文件与粘贴正文没有同时出现。
2. 校验扩展名、文件大小和原始链接协议。
3. 计算原始字节的 SHA-256。
4. 根据 SHA-256 检查重复文档；重复时返回 `409`。
5. 将原始素材保存到上传目录。
6. 创建 `sources`、`documents` 和 `ingestion_jobs`。
7. 提交事务并返回 `202 Accepted`。

初始状态：

```text
document.status = draft
job.status       = queued
job.stage        = queued
job.attempts     = 0
```

返回示例：

```json
{
  "document_id": "d547b646-...",
  "job_id": "a321f789-...",
  "status": "queued"
}
```

上传接口只负责可靠接收和排队，不在 HTTP 请求内执行 PDF 提取或 Embedding。

## 4. 入库状态模型

入库过程中有三个相关状态：

| 对象 | 字段 | 状态 |
|---|---|---|
| 文档 | `document.status` | `draft → processing → published/failed` |
| 任务 | `job.status` | `queued → running → succeeded/failed` |
| 阶段 | `job.stage` | `queued → extracting → chunking → embedding → indexing → published` |

整体状态机：

```mermaid
stateDiagram-v2
    [*] --> queued: 上传成功
    queued --> extracting: Worker 领取任务
    extracting --> chunking: 正文提取成功
    chunking --> embedding: 分块成功
    embedding --> indexing: 全部向量生成成功
    indexing --> published: chunks 与文档事务提交
    extracting --> failed: 提取失败
    chunking --> failed: 没有有效片段
    embedding --> failed: TEI 或向量校验失败
    indexing --> failed: 数据库写入失败
    extracting --> queued: 应用重启恢复
    chunking --> queued: 应用重启恢复
    embedding --> queued: 应用重启恢复
    indexing --> queued: 应用重启恢复
    published --> [*]
    failed --> [*]
```

`job.status` 表示任务最终状态，`job.stage` 用于展示当前执行位置。前端每 1.5 秒查询一次：

```http
GET /api/v1/ingestion-jobs/{job_id}
```

执行很快的阶段可能发生在两次轮询之间，因此界面可能看不到每一个中间状态。

## 5. Worker 领取任务

后台 Worker 每秒检查一次队列。没有任务时等待一秒，不进行忙循环。

领取语义等价于：

```sql
SELECT *
FROM ingestion_jobs
WHERE status = 'queued'
ORDER BY created_at
FOR UPDATE SKIP LOCKED
LIMIT 1;
```

`FOR UPDATE SKIP LOCKED` 防止两个 Worker 同时领取同一个任务。当前应用仍按单实例、单 Worker 运行，不应仅依靠这条语句直接进行多实例扩容。

领取成功后立即提交：

```text
job.status       = running
job.stage        = extracting
job.started_at   = 当前时间
job.attempts    += 1
document.status  = processing
```

## 6. extracting：正文提取

提取任务在线程中执行，避免同步文件解析阻塞 FastAPI 事件循环。

不同文件类型的处理：

| 类型 | 行为 |
|---|---|
| Markdown | 清理文本并解析 `#` 到 `######` 标题层级 |
| TXT/粘贴正文 | 清理后作为一个无标题路径的 section |
| PDF | 逐页提取文本，并保存页码 |
| 扫描 PDF | 没有文本层时失败，第一版不包含 OCR |

基础清洗包括：

- 删除空字符；
- 统一换行符；
- 合并连续空格；
- 将三个以上连续换行压缩为两个。

提取成功后：

```text
documents.extracted_text = 完整提取正文
job.stage                = chunking
```

此处提交一次事务，因此提取结果和 `chunking` 状态可以在应用重启后保留。

特殊富媒体占位符目前不会自动删除。例如外部系统产生的 `image_group` 标记应在导入前清理，否则会作为普通文本参与 Embedding。

## 7. chunking：分块

默认参数：

```text
目标大小：约 400 tokens
重叠大小：约 60 tokens
版本：heading-v1
```

分块顺序：

1. 优先保持 Markdown 标题 section 边界。
2. section 内按空行拆分段落。
3. 超长段落按中英文句号、问号和感叹号拆分。
4. 仍然超长的句子按近似 token 长度硬切。
5. 合并段落直到接近 400 tokens。
6. 新块尽可能带上不超过 60 tokens 的上一块尾部段落。

每个结果包含：

```json
{
  "content": "片段正文",
  "heading_path": ["胸部训练动作分类", "卧推动作流程", "握距"],
  "page_number": null,
  "token_count": 126,
  "start_time": null,
  "end_time": null
}
```

如果无法生成任何有效块，任务失败。成功后提交：

```text
job.stage = embedding
```

## 8. embedding：远程向量化

Worker 将全部 chunk 正文交给共享的 `EmbeddingProvider`：

```python
vectors = await embeddings.embed([chunk.content for chunk in chunks])
```

TEI Provider 按 `FITATLAS_EMBEDDING_BATCH_SIZE` 拆分请求：

```http
POST http://192.168.31.13:8088/embed
Content-Type: application/json

{
  "inputs": [
    "第一个片段正文",
    "第二个片段正文"
  ]
}
```

每批响应必须满足：

- 外层数量与输入数量一致；
- 每个向量为 1024 维；
- 元素全部是有限数值；
- 向量范数不为零。

通过校验后，FitAtlas 统一进行 L2 归一化。任意一批连接失败、HTTP 错误、JSON 错误或维度错误都会终止整个任务。

当前只持久化阶段，不持久化批次级进度，因此应用重启后会重新执行整份文档，而不是从某个 TEI 批次继续。

## 9. indexing 与原子发布

全部向量成功后，系统进入数据库写入事务：

1. 删除该文档原有的 chunks。
2. 为每个新 chunk 组合关键词文本。
3. 写入正文、标题路径、页码、时间码、token 数和向量。
4. PostgreSQL 自动生成 `tsvector`。
5. 更新文档的模型版本和分块版本。
6. 将文档和任务标记为成功。

关键词文本由以下内容组合并通过 jieba 分词：

```text
文档标题 + 标签 + 标题路径 + chunk 正文
```

最终一次性提交：

```text
document.status          = published
document.embedding_model = BAAI/bge-m3
document.chunk_version   = heading-v1

job.status      = succeeded
job.stage       = published
job.error       = null
job.finished_at = 当前时间
```

删除旧 chunks、写入新 chunks 和发布文档位于同一个事务。索引失败时事务回滚，不会提交半份新索引。

当前 `indexing` 状态也在这个事务中更新，外部查询通常在最终提交前看不到它，因此前端可能直接显示 `embedding → published`。

## 10. 失败和恢复

任意处理阶段抛出异常后，Worker 使用新数据库会话记录：

```text
job.status      = failed
job.stage       = failed
job.error       = 错误摘要，最多 4000 字符
job.finished_at = 当前时间
document.status = failed
```

常见失败：

- 原始文件丢失或编码错误；
- PDF 没有可提取文本；
- 没有生成有效 chunk；
- TEI 不可达、超时或返回非法向量；
- PostgreSQL 写入失败。

应用启动时，所有遗留的 `running` 任务会恢复为：

```text
job.status = queued
job.stage  = recovered
job.error  = null
```

随后 Worker 从提取阶段重新处理。失败任务不会自动无限重试；重新索引接口会创建一个新的任务：

```http
POST /api/v1/documents/{document_id}/reindex
```

## 11. 检索流程

页面指标、RRF 算例、宽泛查询和分块质量的详细调试方法参见
[检索调试指南](Retrieval_Debugging.md)。

检索入口：

```http
POST /api/v1/search
```

处理流程：

```mermaid
flowchart LR
    Q["用户问题"] --> N["清洗、别名扩展"]
    N --> QE["TEI 查询向量"]
    N --> KW["jieba 关键词"]
    QE --> VS["pgvector cosine Top 20"]
    KW --> TS["PostgreSQL 全文 Top 20"]
    VS --> RRF["Reciprocal Rank Fusion"]
    TS --> RRF
    RRF --> Top["Top 8 上下文与引用"]
```

查询规范化会扩展已配置的中英文别名，例如：

```text
RDL → 罗马尼亚硬拉 romanian deadlift
卧推 → bench press
```

只有 `document.status = published` 的 chunks 会参与检索。系统组合使用：

- pgvector cosine distance 语义召回；
- PostgreSQL `tsvector` 关键词召回。

两路各取默认 20 条，通过 RRF 融合排名：

```text
score += 1 / (60 + rank)
```

最终默认返回 8 条，并映射为 `S1`、`S2` 等引用。引用包含：

- 文档和 chunk ID；
- 标题；
- 来源平台、作者和原始链接；
- Markdown 标题路径；
- PDF 页码；
- 可选字幕时间码。

空知识库会直接返回空结果，不调用 TEI。

## 12. 聊天与 SSE 流程

聊天入口：

```http
POST /api/v1/chat
```

处理步骤：

1. 执行与检索调试页相同的混合检索。
2. 创建或读取 conversation。
3. 保存用户消息。
4. 通过 SSE 发送会话 ID、引用和医疗安全提示标记。
5. 根据 LLM 配置生成回答。
6. 保存助手回答和引用。
7. 发送 `done` 事件。

SSE 事件顺序：

```text
meta → token → token → ... → done
```

`meta` 示例：

```json
{
  "conversation_id": "...",
  "citations": [],
  "medical_notice": true
}
```

回答策略：

| 场景 | 行为 |
|---|---|
| 没有检索结果 | 明确说明知识库证据不足 |
| 未配置 LLM | 返回最相关的前三个原始片段 |
| 已配置 LLM | 仅根据召回材料生成，并要求使用 `[S1]` 引用 |
| 问题包含疼痛、损伤、疾病等词 | 前端展示医疗安全提示 |

LLM 不负责重新检索，也不能直接访问数据库。提示词要求资料不足或互相冲突时明确说明，不得猜测或宣称医疗诊断。

## 13. 一份素材的完整时序

```mermaid
sequenceDiagram
    participant U as 用户
    participant UI as React
    participant API as FastAPI
    participant DB as PostgreSQL
    participant W as Ingestion Worker
    participant T as NAS TEI

    U->>UI: 选择 Markdown 并填写来源
    UI->>API: POST /api/v1/documents
    API->>DB: 保存 source、document、queued job
    DB-->>API: commit
    API-->>UI: 202 + document_id + job_id

    loop 每 1.5 秒
        UI->>API: GET /ingestion-jobs/{id}
        API-->>UI: status + stage
    end

    W->>DB: 领取最早 queued job
    W->>DB: running / extracting
    W->>W: 提取与清洗正文
    W->>DB: 保存 extracted_text / chunking
    W->>W: 按标题和 token 分块
    W->>DB: stage = embedding
    W->>T: POST /embed，分批发送 chunk
    T-->>W: 1024 维向量
    W->>W: 校验并归一化
    W->>DB: 替换 chunks、写向量和关键词
    W->>DB: published / succeeded，原子提交
    UI->>API: 查询到 succeeded
    UI-->>U: 入库完成，可以检索
```

## 14. 当前限制

- 入库 Worker 位于 FastAPI 进程内，默认只适合单应用实例。
- 没有 Redis 或独立任务队列。
- Embedding 阶段没有批次进度、心跳和断点续传。
- `indexing` 状态通常太短，前端可能观察不到。
- `ready` 健康检查暂不验证 TEI 和 LLM。
- 扫描 PDF、图片和音视频暂不包含 OCR/转写。
- 直接粘贴正文按 TXT 处理，不能保留 Markdown 标题路径。
- 切换模型、revision、pooling 或分块策略后必须重建索引。

## 15. 关键实现位置

| 功能 | 文件 |
|---|---|
| 应用启动与服务装配 | `src/fitatlas/main.py` |
| 上传、任务查询、搜索和聊天 API | `src/fitatlas/api.py` |
| 数据模型与状态枚举 | `src/fitatlas/models.py` |
| 入库 Worker 和恢复逻辑 | `src/fitatlas/services/ingestion.py` |
| 文本清洗、标题解析、分块和别名 | `src/fitatlas/services/text.py` |
| 本地与 TEI Embedding Provider | `src/fitatlas/services/providers.py` |
| pgvector、关键词检索与 RRF | `src/fitatlas/services/retrieval.py` |
| 前端上传轮询和 SSE 消费 | `frontend/src/App.tsx`、`frontend/src/api.ts` |
