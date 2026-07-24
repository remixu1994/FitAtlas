# FitAtlas Embedding 设计

## 1. 目标与范围

Embedding 子系统负责把素材片段和用户查询映射到同一个向量空间，使 FitAtlas 能够召回字面表达不同但语义接近的健身知识。它同时服务于两条链路：

- 入库：对文档分块批量生成向量，写入 PostgreSQL `chunks.embedding`。
- 检索：对规范化后的问题生成查询向量，执行 pgvector 余弦近邻检索。

第一版面向单实例、100–1000 篇素材和可信局域网，优先保证来源可追溯、索引可重建和运维简单。它不负责文本提取、关键词检索、RRF 融合或 LLM 回答生成，但会为这些流程提供语义召回候选。

## 2. 当前设计摘要

| 项目 | 当前实现 |
|---|---|
| Provider | 本地 `LocalBgeM3Provider` 或远程 `TeiEmbeddingProvider` |
| 模型 | `BAAI/bge-m3` |
| 输出维度 | 1024 |
| 相似度 | 归一化向量 + cosine distance |
| 推理设备 | 本地 CPU 默认，或 NAS 上的 TEI |
| 批大小 | 8 |
| 并发 | 本地 Provider 串行执行；TEI 由服务端调度 |
| 模型加载 | 本地首次调用时懒加载；TEI 由远程服务管理 |
| 调度 | FastAPI 进程内的异步 Ingestion Worker |
| 向量存储 | PostgreSQL 17 + pgvector `vector(1024)` |
| 向量索引 | HNSW，`vector_cosine_ops` |
| 混合检索 | 向量 Top N + 全文 Top N + RRF |

关键实现位置：

- 配置：[config.py](../src/fitatlas/config.py)
- Provider：[providers.py](../src/fitatlas/services/providers.py)
- 入库 Worker：[ingestion.py](../src/fitatlas/services/ingestion.py)
- 混合检索：[retrieval.py](../src/fitatlas/services/retrieval.py)
- 数据模型：[models.py](../src/fitatlas/models.py)

## 3. 系统边界

```mermaid
flowchart LR
    U["素材维护者"] --> UI["React 工作台"]
    UI --> API["FastAPI 导入 API"]
    API --> FS[("原始素材")]
    API --> DB[("PostgreSQL")]
    DB --> W["Ingestion Worker"]
    W --> P["LocalBgeM3Provider"]
    P --> HF[("Hugging Face 模型缓存")]
    P --> CPU["CPU 推理"]
    W --> V[("pgvector + 全文索引")]

    Q["用户问题"] --> R["RetrievalService"]
    R --> P
    R --> V
    V --> RRF["RRF 融合"]
    RRF --> C["带来源的候选片段"]
```

Embedding Provider 不直接访问数据库。调用方负责准备文本列表、保存返回向量，并保证文档向量和查询向量使用同一个模型版本。

## 4. 入库流程

### 4.1 端到端流程

```mermaid
flowchart TD
    A["上传文件或粘贴文本"] --> B["类型、大小和 URL 校验"]
    B --> C["计算 SHA-256，检查重复内容"]
    C --> D["保存原始素材"]
    D --> E["写入 Source 和 draft Document"]
    E --> F["创建 queued IngestionJob"]
    F --> G["Worker 领取最早任务"]
    G --> H["提取并清洗文本"]
    H --> I["按 400 tokens / 60 overlap 分块"]
    I --> J["进入 embedding 阶段"]
    J --> K{"模型已在内存?"}
    K -->|"否"| L["检查或下载模型缓存"]
    L --> M["从磁盘加载 BGE-M3"]
    K -->|"是"| N["批量编码片段"]
    M --> N
    N --> O["归一化 1024 维向量"]
    O --> P["删除该文档旧 chunks"]
    P --> Q["写入 chunk、向量和 search_text"]
    Q --> R["更新 HNSW / GIN 索引"]
    R --> S["标记 published / succeeded"]
```

### 4.2 API 接收阶段

`POST /api/v1/documents` 同时支持文件和粘贴文本，两者只能选择一种。API 在返回前完成：

1. 校验扩展名、内容大小和原始链接。
2. 计算内容 SHA-256，拒绝数据库中已有的相同内容。
3. 将原始内容保存到 `FITATLAS_UPLOAD_DIR/{document_id}/`。
4. 先刷新 `Source` 和 `Document`，再创建带外键的 `IngestionJob`。
5. 提交事务并返回 `202`、`document_id` 和 `job_id`。

此阶段不生成向量。前端收到 `202` 后每 1.5 秒查询一次任务，因此浏览器网络面板中的大量同名 GET 请求只是状态轮询，不代表重复执行 Embedding。

### 4.3 Worker 调度阶段

Worker 每秒检查一次队列，使用 `FOR UPDATE SKIP LOCKED` 领取最早的 `queued` 任务。领取后将任务设为 `running / extracting`，并把文档设为 `processing`。

当前进程启动时会把遗留的 `running` 任务恢复为 `queued / recovered`。这保证进程重启后任务能够重试，但不能区分上一次是在下载、加载还是计算向量时中断。

### 4.4 文本提取与分块

- TXT 和粘贴文本：按 UTF-8 读取并清洗。
- Markdown：保留标题路径。
- 文本型 PDF：逐页提取并保留页码。
- 扫描 PDF：没有文本层时失败，当前不执行 OCR。

清洗后的全文写入 `documents.extracted_text`。默认分块目标为 400 tokens、重叠 60 tokens；这里的 token 是稳定的近似计数，不等同于 BGE-M3 tokenizer 的精确 token。

### 4.5 向量生成

`FITATLAS_EMBEDDING_PROVIDER=local` 时，Provider 首次执行 `_load()` 并在应用进程内推理。

Provider 首次执行 `_load()` 时调用：

```python
SentenceTransformer(model_name, device=device)
```

如果本机没有完整缓存，这一步会先下载模型。随后 `_encode()` 使用：

```python
model.encode(
    texts,
    normalize_embeddings=True,
    show_progress_bar=False,
    batch_size=8,
)
```

同步的模型加载和 CPU 推理通过 `anyio.to_thread.run_sync` 放到工作线程，避免阻塞 FastAPI 事件循环。Provider 外层使用 `asyncio.Lock`，确保同一进程内只有一个 Embedding 调用进入模型；入库与查询会共享这把锁。

`FITATLAS_EMBEDDING_PROVIDER=tei` 时，应用把文本按
`FITATLAS_EMBEDDING_BATCH_SIZE` 拆批，调用 `${FITATLAS_EMBEDDING_BASE_URL}/embed`。
远程响应必须与输入数量一致，每条向量必须是配置的 1024 维、仅含有限数值且范数非零。
Provider 会再次进行 L2 归一化，因此不依赖 TEI 是否已经归一化输出。连接失败、HTTP 错误或
响应契约错误都会让当前入库任务失败，不会发布半成品 chunks。

### 4.6 索引写入

向量生成成功后，Worker 执行原子更新：

1. 删除该文档已有的 chunks。
2. 写入正文、标题路径、页码、时间码、token 数和 1024 维向量。
3. 将标题、标签、标题路径和正文组合后分词，写入 `search_text`。
4. PostgreSQL 通过计算列生成 `search_vector`。
5. 更新文档的 `embedding_model` 和 `chunk_version`。
6. 将文档标记为 `published`，任务标记为 `succeeded / published`。

只有完整成功后，新 chunks 才会提交。Embedding 失败不会发布半成品向量。

## 5. 任务状态机

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> extracting: Worker 领取
    extracting --> chunking: 文本提取成功
    chunking --> embedding: 分块成功
    embedding --> indexing: 向量生成成功
    indexing --> published: 数据库提交成功
    extracting --> failed: 提取异常
    chunking --> failed: 无有效片段
    embedding --> failed: 下载、加载或推理异常
    indexing --> failed: 数据库异常
    extracting --> queued: 进程重启恢复
    embedding --> queued: 进程重启恢复
    indexing --> queued: 进程重启恢复
```

当前 `embedding` 状态覆盖三个内部步骤：下载模型、加载模型和计算向量。任务表没有阶段进度、心跳或阶段开始时间，因此第一次冷启动时容易被误判为卡死。

## 6. 冷启动与热路径

```mermaid
sequenceDiagram
    participant W as Worker
    participant P as Provider
    participant C as 模型缓存
    participant M as BGE-M3
    participant D as PostgreSQL

    W->>P: embed(chunks)
    P->>P: 获取进程内异步锁
    alt 第一次调用且无缓存
        P->>C: 下载约 2.29 GB 文件
        C-->>P: 返回完整模型快照
        P->>M: 从磁盘加载权重到内存
    else 进程重启但已有缓存
        C-->>P: 读取本地模型快照
        P->>M: 重新加载权重到内存
    else 同一进程的后续调用
        P->>M: 复用内存中的模型
    end
    M-->>P: 归一化向量
    P-->>W: list[list[float]]
    W->>D: 写入 chunks 并发布文档
```

三种运行状态的预期差异：

| 状态 | 网络下载 | 模型加载 | 典型表现 |
|---|---|---|---|
| 冷启动、无缓存 | 有 | 有 | 最慢，状态长时间停留在 `embedding` |
| 进程重启、有缓存 | 无 | 有 | 数秒到几十秒，取决于磁盘、CPU 和内存 |
| 同一进程热调用 | 无 | 无 | 主要耗时来自分块数量和 CPU 推理 |

### 6.1 首次任务实测基线

2026-07-22 在 Windows CPU 开发环境导入一份 469 B 文本，得到 1 个 chunk：

| 指标 | 实测 |
|---|---:|
| 创建任务到 Worker 开始 | 3.9 秒 |
| Worker 开始到发布 | 120.3 秒 |
| 端到端 | 124.1 秒 |
| BGE-M3 缓存总量 | 约 2.29 GB |
| 最大权重文件 | 约 2.27 GB |
| 发布前最后一个缓存文件完成时间 | 距发布约 6 秒 |

日志显示 Hugging Face 因未安装 `hf_xet` 而退回普通 HTTP 下载；Windows 未启用缓存符号链接。这次耗时主要是一次性下载和加载，单个片段的实际向量计算不是瓶颈。

本地开发当前使用 Hugging Face 默认缓存：

```text
C:\Users\<user>\.cache\huggingface\hub\models--BAAI--bge-m3
```

生产镜像设置 `HF_HOME=/models/huggingface`，Compose 将其挂载为持久化模型缓存。若希望 Windows 本地也使用项目缓存，应新增明确的缓存配置并通过 `SentenceTransformer(..., cache_folder=...)` 传入，而不是只在 `.env` 中放一个未被代码读取的变量。

## 7. 查询侧 Embedding

```mermaid
flowchart TD
    A["原始问题"] --> B["别名扩展与规范化"]
    B --> C["BGE-M3 查询向量"]
    C --> D["pgvector cosine Top 20"]
    B --> E["jieba 分词"]
    E --> F["PostgreSQL FTS Top 20"]
    D --> G["Reciprocal Rank Fusion"]
    F --> G
    G --> H["Top 8 引用片段"]
```

查询向量与文档向量复用同一个 Provider 和内存模型。查询前先检查是否存在已发布 chunk；空知识库不会触发模型加载。

向量检索按 cosine distance 排序，并通过 `FITATLAS_MIN_VECTOR_SIMILARITY` 过滤低相似度结果。关键词检索使用 PostgreSQL `simple` 配置，两个候选集合按排名执行 RRF，避免直接混合不同量纲的原始分数。

由于查询与入库共享 Provider 锁，长时间的批量入库 Embedding 会让查询等待。当前单实例和小语料规模可以接受；扩大并发前必须通过指标验证。

## 8. 数据契约与版本约束

### 8.1 Provider 接口

```python
async def embed(texts: Sequence[str]) -> list[list[float]]
```

约束：

- 输出数量必须和输入文本数量一致。
- 每个向量必须是 1024 维。
- 文档与查询必须使用相同模型和归一化策略。
- Provider 不提交数据库事务。
- 调用方负责空输入、错误处理和持久化。

### 8.2 数据库约束

`chunks.embedding` 固定为 `vector(1024)`，HNSW 使用 `vector_cosine_ops`。因此：

- 升级到另一个 1024 维模型仍需全量重新索引，不能混用旧向量。
- 升级到不同维度模型必须先做数据库迁移，并重建 HNSW 索引。
- `documents.embedding_model` 记录当前模型名。
- `documents.chunk_version` 记录分块算法版本。

更换模型时应先备份数据库和原始素材，再在低峰期执行全量 reindex，并用固定问题集比较 Recall@5 和查询延迟。

## 9. 并发、内存与部署

- `_model` 是进程内单例，不是主机级单例。
- `_lock` 只约束当前进程；启动多个 Uvicorn Worker 会各自加载一份约 2 GB 级模型。
- 当前应用内 Worker 也是进程内实例，多进程部署会产生多个任务消费者。
- 数据库的 `SKIP LOCKED` 能避免同一任务被重复领取，但不能避免多份模型占用内存。
- CPU 推理运行在线程池中，API 仍能响应健康检查和任务轮询。
- 第一版应保持单 Uvicorn Worker；需要水平扩容时，应拆分独立 Ingestion Worker 或独立 Embedding 服务。

## 10. 失败处理与恢复

| 故障 | 当前行为 | 风险 |
|---|---|---|
| 模型下载失败 | Worker 捕获异常，任务和文档标记 `failed` | 错误只在任务详情中显示 |
| 模型加载失败 | 同上 | 可能是内存不足或缓存损坏 |
| 推理失败 | 同上 | 没有单独的批次重试 |
| 进程终止 | 下次启动把 `running` 任务恢复为 `queued` | 无法知道上次精确中断点 |
| 数据库写入失败 | 事务回滚，文档不发布 | 需要查看日志和任务错误 |
| Embedding 长时间无响应 | 状态持续显示 `embedding` | 当前没有超时或 heartbeat |

单文档重新索引会复用保留的原始文件。全量重新索引会跳过已有活动任务的文档。重新索引先生成新向量，成功进入 indexing 后才替换旧 chunks。

## 11. 可观测性改进设计

建议把当前粗粒度阶段扩展为：

```text
queued
extracting
chunking
waiting_for_embedding
downloading_model
loading_model
embedding 3/24
indexing
published
failed
```

建议为 `ingestion_jobs` 增加：

| 字段 | 用途 |
|---|---|
| `progress_current` / `progress_total` | 显示片段或批次进度 |
| `stage_started_at` | 计算各阶段耗时 |
| `heartbeat_at` | 判断 Worker 是否仍在工作 |
| `model_downloaded_bytes` / `model_total_bytes` | 显示首次下载进度 |
| `worker_id` | 定位处理任务的实例 |

同时记录以下指标：

- 模型下载、加载和首次推理耗时。
- 每批片段数量、字符数和 token 数。
- 每批 encode 延迟和 chunks/second。
- Provider 锁等待时间。
- 查询向量生成 P50/P95。
- Worker 队列长度和最老任务等待时间。
- 进程常驻内存与模型缓存体积。

## 12. 演进路线

### P0：改善首次使用体验

1. 支持显式模型缓存目录。
2. 增加启动后后台预热或管理员手动预热命令。
3. 拆分下载、加载和 Embedding 状态。
4. 增加 heartbeat 和合理的任务超时。
5. 前端展示“首次下载约 2.3 GB”的说明。

### P1：提升吞吐和可观测性

1. 按 batch 记录进度和耗时。
2. 对前端轮询使用退避策略。
3. 增加模型加载状态与 Worker 指标端点。
4. 根据 CPU、GPU 和内存基线调整 batch size。

### P2：Provider 扩展

1. 已完成 Hugging Face TEI 局域网 Provider。
2. 按需增加 OpenAI-compatible Embedding Provider。
3. 评估 TEI GPU 部署并记录 CPU/GPU 基线。
4. 对多进程部署拆分独立 Worker 和任务队列。
5. 通过黄金问题集决定是否引入更小模型、量化模型或 Reranker。

## 13. 验收标准

- 冷启动时能区分下载、加载和计算，不再只显示 `embedding`。
- 热路径导入的每阶段耗时可查询。
- 同一模型下，文档向量和查询向量维度、归一化策略一致。
- 进程重启后任务可恢复，已发布文档不会出现半写入 chunks。
- 模型升级流程包含数据库维度检查、全量 reindex 和检索评测。
- 单实例峰值内存、缓存体积和查询 P95 有可重复的基线记录。
