# FitAtlas 概要架构设计

## 1. 项目目标

FitAtlas 是一个面向健身领域的、来源可追溯的 RAG 知识库。第一阶段解决三个问题：把散落在 Markdown、文本和 PDF 中的健身资料规范入库；通过中文友好的混合检索找到证据；让问答结果能够回到原作者、原链接和原始页码。

项目首先是可复用的知识基础设施，其次才是聊天应用。后续训练计划、教练工具、动作分析等产品都可以复用相同的知识 API。

### 第一阶段边界

包含：

- 人工上传 Markdown、TXT、文本型 PDF；
- 来源、作者、链接、标签、版权备注管理；
- 文本提取、清洗、分块、Embedding 和索引；
- 向量与关键词混合检索；
- 带来源引用的流式问答和检索调试页面；
- Windows 开发与 Unraid Docker Compose 部署。

不包含：

- 绕过平台访问控制的抖音、小红书自动抓取；
- 扫描 PDF 的 OCR、视频下载和语音转写；
- 用户账号、多租户或公网开放；
- 训练计划、医疗诊断、知识图谱和动作视频分析。

## 2. 架构原则

1. **证据优先**：生成模型只能基于检索片段回答，每条引用必须指向真实 chunk。
2. **单一数据源**：结构化元数据、关键词索引和向量统一存储在 PostgreSQL，降低 NAS 运维成本。
3. **显式管道**：不依赖 LangChain/LlamaIndex，解析、检索融合和提示词均为可读业务代码。
4. **模型可替换**：Embedding、LLM 和未来的 Reranker 使用 Provider 接口隔离。
5. **可重建**：原始素材永久保留；Embedding 模型或分块策略升级后可重新生成 chunk。
6. **安全降级**：没有 LLM 时仍可检索；没有证据时拒绝推测；健康相关问题显示风险提示。

## 3. 系统上下文

```mermaid
flowchart LR
    U["知识维护者"] -->|"上传与检查"| WEB["React + TypeScript 工作台"]
    Q["知识使用者"] -->|"检索与提问"| WEB
    WEB --> API["FastAPI 应用"]
    API --> DB[("PostgreSQL + pgvector")]
    API --> FS[("原始素材目录")]
    API --> EMB["本地 BGE-M3"]
    API -->|"OpenAI-compatible，可选"| LLM["云端或本地 LLM"]
```

### 运行组件

| 组件 | 职责 | 第一版技术 |
|---|---|---|
| Web | 问答、检索调试、素材导入和知识库管理 | React 19 + TypeScript 7 + Vite 8 |
| API | REST、SSE、统计与任务调度 | FastAPI |
| Ingestion worker | 恢复并串行执行数据库中的入库任务 | 应用内异步任务 |
| Embedding | 文档与查询的 1024 维向量 | `BAAI/bge-m3`，CPU 默认 |
| Storage | 元数据、任务、全文索引、向量 | PostgreSQL 17 + pgvector 0.8 |
| Generation | 基于证据合成回答 | OpenAI-compatible Chat API，可选 |

采用应用内 worker 是针对 100–1000 篇、单实例和 16 GB NAS 的有意取舍。任务状态在数据库持久化，进程重启会将中断任务重新排队。如果未来需要多个应用实例或高吞吐批处理，再拆分独立 worker 和消息队列。

## 4. 核心数据流

### 4.1 入库

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as API
    participant D as PostgreSQL
    participant W as Worker
    participant E as BGE-M3

    U->>A: 上传文件 + 来源元数据
    A->>A: 类型、大小、SHA-256 校验
    A->>D: 保存 source/document/queued job
    A-->>U: 202 + document_id + job_id
    W->>D: FOR UPDATE SKIP LOCKED 领取任务
    W->>W: 提取、清洗、按标题分块、中文分词
    W->>E: 批量生成向量
    W->>D: 原子替换 chunks 并标记 published
    U->>A: 查询任务状态
    A-->>U: queued/running/succeeded/failed
```

文档以内容 SHA-256 去重。默认分块目标 400 tokens、重叠 60 tokens；Markdown 保存标题路径，PDF 保存页码。`embedding_model` 和 `chunk_version` 记录生成版本。

### 4.2 检索与问答

```mermaid
flowchart TD
    Q["用户问题"] --> N["别名扩展与规范化"]
    N --> V["BGE-M3 查询向量"]
    N --> K["jieba 分词与 tsquery"]
    V --> VS["pgvector cosine Top 20"]
    K --> KS["PostgreSQL keyword Top 20"]
    VS --> RRF["Reciprocal Rank Fusion"]
    KS --> RRF
    RRF --> C["Top 8 引用上下文"]
    C -->|"已配置 LLM"| G["流式证据回答"]
    C -->|"未配置 LLM"| F["相关片段降级回答"]
```

RRF 使用排名而不是不同量纲的原始分数，避免手工归一化。动作缩写会扩展为中英文同义词，例如 `RDL → 罗马尼亚硬拉 → Romanian Deadlift`。

## 5. 数据设计

| 表 | 主要内容 |
|---|---|
| `sources` | 平台、链接、作者、发布日期、版权备注 |
| `documents` | 文件、哈希、解析文本、状态、标签、版本 |
| `chunks` | 内容、标题路径、页码、分词文本、tsvector、1024 维向量 |
| `ingestion_jobs` | 状态、处理阶段、尝试次数、错误、起止时间 |
| `taxonomy_terms` | 动作、肌群、器械、错误、纠正等规范词和别名 |
| `document_terms` | 文档与分类词的多对多关系 |
| `conversations` / `messages` | 问答记录和当时使用的引用快照 |

`chunks` 对向量建立 HNSW cosine 索引，对 `search_vector` 建立 GIN 索引。删除文档时 chunk 和任务级联删除，来源记录采用限制删除，避免破坏溯源。

## 6. 技术选型

### PostgreSQL + pgvector，而非 Qdrant/Milvus

第一阶段规模小，PostgreSQL 同时满足事务、关系、过滤、关键词和向量检索。独立向量库会引入双写、一致性、备份和权限配置。只有在性能基线证明 PostgreSQL 是瓶颈时才迁移。

### BGE-M3，而非仅云端 Embedding

BGE-M3 支持中英文、长文本和 1024 维稠密向量，适合中文平台内容与英文健身术语混合的语料。模型默认在局域网运行，避免素材为生成向量而外发。Provider 边界允许未来增加 OpenAI-compatible Embedding。

### 应用层中文分词

应用使用 jieba 将中文和英文词写成以空格分隔的 `search_text`，再使用 PostgreSQL 内置 `simple` 配置生成 `tsvector`。这样无需在 Unraid 的数据库镜像中编译 pg_jieba/zhparser。

## 7. 部署与安全边界

```mermaid
flowchart TB
  subgraph NAS["Unraid NAS"]
    subgraph NET["fitatlas Docker network"]
      APP["fitatlas app :8000"]
      PG["pgvector PostgreSQL :5432"]
    end
    UP[("uploads share")]
    MC[("model-cache share")]
    PD[("postgres share")]
    APP --- UP
    APP --- MC
    PG --- PD
  end
  LAN["可信局域网"] --> APP
  APP --> PG
  APP -. "可选 HTTPS" .-> CLOUD["LLM API"]
```

- PostgreSQL 不映射到宿主机端口，仅应用容器可访问。
- `.env` 保存数据库密码与 LLM Key，不提交 Git。
- Web 第一版没有认证，必须限制在可信局域网；公网访问前必须增加 TLS、认证和速率限制。
- 上传限制扩展名与大小，并使用服务端生成目录，避免路径穿越。
- 三类数据卷分开备份：数据库、原始素材、模型缓存；模型缓存可重建，不是关键备份。
- 来源内容只用于获得授权或个人学习场景，不实现绕过登录、反爬和访问控制。

## 8. 可观测性、验收与演进

- `/health/live` 验证进程，`/health/ready` 验证数据库。
- 入库任务记录阶段和错误；API 错误使用标准 HTTP 状态码。
- 黄金问题集至少 30 条，使用 `fitatlas-eval` 计算 Recall@5 代理指标，初始目标不低于 80%。
- 记录 1000 篇素材的入库时间、查询延迟、CPU、内存和数据体积作为基线。
- 第二阶段按证据依次评估：BGE reranker、OCR/转写、自动标签、结构化实体、知识图谱和独立向量数据库。

## 9. 关键风险

| 风险 | 当前控制 |
|---|---|
| NAS CPU 首次下载/推理较慢 | 持久化模型缓存，串行任务，支持在性能更好的机器预下载 |
| 来源质量不一致 | 保存出处与版权备注，回答展示引用，不自动采集 |
| 检索到但回答仍幻觉 | 低温度、证据限定提示词、无证据拒答、引用快照 |
| 健身问题可能涉及医疗 | 关键词触发安全提示，禁止把回答表述为诊断 |
| 模型升级导致向量不兼容 | 记录模型和分块版本，提供单文档重建接口 |
