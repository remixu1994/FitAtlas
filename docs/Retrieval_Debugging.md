# FitAtlas 检索调试指南

## 1. 目的

检索调试页面用于观察用户问题经过处理后，系统召回了哪些知识片段、每个片段来自哪一路检索，以及最终为什么得到当前排序。

它只执行检索，不调用 LLM：

```text
问题 → 查询规范化 → 向量召回 + 关键词召回 → RRF 融合 → 返回片段
```

知识问答页面会复用相同的检索结果，再把 Top N 片段交给 LLM。因此，应该先保证检索结果完整、相关、可追溯，再调试生成回答。

## 2. 检索流程

```mermaid
flowchart LR
    Q["用户问题"] --> N["清洗与别名扩展"]
    N --> E["NAS TEI<br/>BGE-M3 查询向量"]
    N --> K["jieba 分词<br/>关键词查询"]
    E --> V["pgvector cosine<br/>候选 Top 20"]
    K --> T["PostgreSQL 全文检索<br/>候选 Top 20"]
    V --> R["RRF 排名融合"]
    T --> R
    R --> O["最终 Top 8<br/>片段与引用"]
```

检索接口：

```http
POST /api/v1/search
Content-Type: application/json

{
  "query": "卧推时手肘应该保持多少度？",
  "limit": 8
}
```

返回内容包括：

- 原始查询；
- 规范化查询；
- 排序后的知识片段；
- RRF 分数；
- 向量排名；
- 关键词排名；
- 标题、来源、作者、链接、标题路径和页码等引用信息。

## 3. 查询规范化

系统首先清理空白字符、转换小写，并扩展已配置的动作别名。

示例：

```text
RDL
```

扩展为：

```text
rdl 罗马尼亚硬拉 romanian deadlift
```

当前内置示例包括：

```text
RDL ↔ 罗马尼亚硬拉 ↔ Romanian Deadlift
深蹲 ↔ squat
硬拉 ↔ deadlift
卧推 ↔ bench press
```

页面中的“规范化查询”是实际进入向量检索和关键词检索的文本。没有命中别名的普通查询，例如“胸部”，规范化后基本保持不变。

## 4. 向量检索

系统将规范化查询发送给配置的 Embedding Provider。当前使用 NAS 上的 Hugging Face TEI：

```http
POST http://192.168.31.13:8088/embed
Content-Type: application/json

{
  "inputs": ["卧推时手肘应该保持多少度？"]
}
```

BGE-M3 返回 1024 维查询向量，FitAtlas 校验维度和数值后执行 L2 归一化。

PostgreSQL 使用 pgvector 计算：

```text
cosine distance = 1 - cosine similarity
```

系统只保留达到最低相似度的结果：

```dotenv
FITATLAS_MIN_VECTOR_SIMILARITY=0.40
```

然后按 cosine distance 从小到大排序，默认最多保留：

```dotenv
FITATLAS_VECTOR_CANDIDATES=20
```

页面中的 `VECTOR` 是候选名次：

```text
VECTOR 1 = 向量检索排名第一
VECTOR 5 = 向量检索排名第五
```

它不是 cosine similarity，也不是相关度百分比。当前 API 没有返回原始 cosine distance，因此只能从排名判断相对位置，不能观察绝对相似度。

## 5. 关键词检索

规范化查询还会经过 jieba 分词，并生成 PostgreSQL `websearch_to_tsquery` 查询。

每个 chunk 入库时，其关键词索引由以下内容组成：

```text
文档标题
+ 文档标签
+ Markdown 标题路径
+ chunk 正文
```

组合文本经过中文分词后写入 `search_text`，PostgreSQL 自动生成 `tsvector`。

默认最多保留：

```dotenv
FITATLAS_KEYWORD_CANDIDATES=20
```

页面中的 `KEYWORD` 同样表示候选名次：

```text
KEYWORD 1 = 关键词检索排名第一
KEYWORD 10 = 关键词检索排名第十
```

它不是关键词命中次数或相关度百分比。

把文档标题加入每个 chunk 的索引，可以提高文档级主题召回，但也意味着宽泛查询可能命中同一文档下的大量片段。例如文档标题为“胸部训练”时，查询“胸部”会让该文档的很多 chunk 获得关键词候选资格。

## 6. RRF 排名融合

向量检索和关键词检索的原始分数量纲不同，不能直接相加：

- pgvector 使用 cosine distance；
- PostgreSQL 全文检索使用 `ts_rank_cd`。

系统使用 Reciprocal Rank Fusion，只融合两路候选的名次：

```text
RRF = 1 / (60 + vector_rank)
    + 1 / (60 + keyword_rank)
```

其中 `60` 是当前固定的 RRF 平滑参数。名次数字越小，贡献越大。

### 示例一：两路排名都高

```text
VECTOR  = 2
KEYWORD = 1
```

计算：

```text
1 / 62 + 1 / 61
≈ 0.016129 + 0.016393
≈ 0.032522
```

页面显示：

```text
RRF 0.0325
```

该片段同时具备较强的语义相关性和字面相关性，通常会排在前面。

### 示例二：向量很高、关键词较低

```text
VECTOR  = 1
KEYWORD = 17
```

计算：

```text
1 / 61 + 1 / 77
≈ 0.0294
```

它虽然是向量检索第一名，但因为关键词排名较低，融合后可能落到第六或第七。

### 只有一路召回

如果片段只出现在一路候选中，只计算该路的贡献。例如只有向量排名第一：

```text
RRF = 1 / 61 ≈ 0.0164
```

RRF 是同一次查询内的相对排序信号，不是可信度、概率或百分比。不同查询之间不应直接比较 RRF 数值。

## 7. 页面指标解读

| 表现 | 常见含义 |
|---|---|
| VECTOR 高、KEYWORD 高 | 语义和字面都相关，通常最可靠 |
| VECTOR 高、KEYWORD 低 | 表达方式不同，但语义接近 |
| VECTOR 低、KEYWORD 高 | 出现相同词，整体语义可能较弱 |
| 两者都较低 | 候选池尾部结果，应检查是否仍有上下文价值 |
| 只有 VECTOR | 纯语义召回 |
| 只有 KEYWORD | 纯字面召回 |

这里的“高”表示排名数字小：

```text
排名 1 优于排名 2，排名 2 优于排名 10
```

调试时还应展开结果，检查：

- chunk 正文是否完整；
- 标题路径是否提供了必要上下文；
- 是否来自正确文档；
- 原始链接、作者和页码能否回溯；
- 同一文档是否占据过多候选；
- Top 5 是否包含回答问题所需的证据。

## 8. 宽泛查询的表现

查询：

```text
胸部
```

主要用于确认主题文档能否被找到，不适合验证精准召回。

如果文档标题是“胸部训练”，标题会被加入该文档每一个 chunk 的关键词索引。因此，大量来自同一文档的片段可能进入关键词候选。

同时，“胸部”本身语义过于宽泛，可能对应：

- 胸肌功能；
- 卧推动作；
- 飞鸟动作；
- 上胸训练；
- 肩部安全；
- 训练安排。

系统无法根据一个主题词判断用户具体需要哪个小节。

更适合评测的查询：

```text
卧推时手肘应该保持多少度？
上斜卧推应该设置多少角度？
卧推时怎样保持肩胛稳定？
为什么练胸时肩前束更酸？
龙门架夹胸时手臂应该怎样移动？
```

这类问题有明确答案目标，可以检查正确片段是否进入 Top 5。

## 9. 识别分块问题

如果检索结果只有：

```text
比如：
```

或者：

```text
不是：
```

通常不是检索算法计算错误，而是入库时生成的 chunk 太短、缺乏独立语义。

当前分块策略优先保持 Markdown 标题边界，每个 section 独立分块，不跨标题合并短 section。大量短标题、短段落可能产生零碎 chunk。

例如原文：

```markdown
### 动作关键

不是：

❌ 肩膀向前顶

而是：

✅ 胸肌带动大臂靠近身体中线
```

如果标题结构或空行使用过多，检索页面可能显示缺乏上下文的短片段。

可采用的改进方向：

1. 导入前合并没有独立意义的短句。
2. 在分块器中设置最小 chunk token 数。
3. 将过短 section 与相邻同级或父级 section 合并。
4. 检索展示时同时显示标题路径和相邻上下文。
5. 对同一文档设置最终结果数量上限，增加来源多样性。

其中第 2～5 项属于后续代码优化，需要通过黄金问题集验证后再调整。

## 10. 推荐调试顺序

### 第一步：检查入库状态

确认文档状态为：

```text
published
```

并确认 chunks 数量不是零。

### 第二步：使用有明确答案的问题

避免只搜索：

```text
胸部
深蹲
训练
```

优先使用：

```text
卧推杠铃应该落在身体什么位置？
```

### 第三步：检查 Top 5

判断：

- 正确证据是否出现；
- 正确证据排在第几；
- 是否包含明显无关片段；
- 是否出现大量同文档重复结果。

### 第四步：比较两路排名

- VECTOR 好、KEYWORD 差：检查术语、标签和分词。
- KEYWORD 好、VECTOR 差：检查片段是否只包含相同词但语义不完整。
- 两路都差：优先检查分块、问题表达和知识库是否真的包含答案。

### 第五步：最后检查生成回答

只有当检索结果已经包含完整证据时，才调试 LLM 提示词。不能通过修改提示词弥补没有召回正确证据的问题。

## 11. 检索质量评测

建议为每个问题记录期望命中的文档和 chunk，至少观察：

```text
Recall@5
MRR
无答案问题误召回
同文档结果占比
引用可回溯率
```

初始目标：

```text
Recall@5 ≥ 80%
```

黄金问题集应包含：

- 中文动作名称；
- 英文缩写；
- 中英文混合查询；
- 相似动作区分；
- 明确无答案的问题；
- 不同来源的冲突说法；
- 疼痛和康复等需要安全提示的问题。

## 12. 当前参数

| 配置 | 默认值 | 作用 |
|---|---:|---|
| `FITATLAS_VECTOR_CANDIDATES` | 20 | 向量召回候选数 |
| `FITATLAS_KEYWORD_CANDIDATES` | 20 | 关键词召回候选数 |
| `FITATLAS_CONTEXT_LIMIT` | 8 | 默认最终结果数 |
| `FITATLAS_MIN_VECTOR_SIMILARITY` | 0.40 | 最低向量相似度 |
| RRF `k` | 60 | 排名融合平滑参数，当前写在代码中 |

调整原则：

- 不要只根据单个查询调整参数；
- 使用固定黄金问题集比较调整前后结果；
- 增加候选数会提高召回，也会增加噪声和查询成本；
- 提高最低相似度会减少弱相关结果，也可能降低 Recall；
- RRF 只能融合已经召回的候选，不能找回两路都没有召回的知识。

## 13. 关键实现位置

### 输出一次真实链路日志

链路日志默认关闭。需要调试单次检索时执行：

```powershell
uv run fitatlas-trace-retrieval "卧推时手肘应该保持多少度？"
```

或使用当前虚拟环境：

```powershell
.\.venv\Scripts\python.exe -m fitatlas.trace_retrieval "胸部"
```

命令会同时打印并保存以下事件：

```text
search.started
query.normalized
postgres.published_count.started/completed
tei.embedding.started/completed
postgres.vector_search.started/completed
query.keyword_tokens
postgres.keyword_search.started/completed
rrf.completed
search.completed
```

日志包含查询文本、TEI 地址、模型、向量维度、范数和前 8 个数值，以及两路候选和最终
RRF 排名。为了控制日志体积，不会输出完整的 1024 个浮点数，也不会记录 API Key 或数据库
密码。

如需让常规 API 请求也输出相同日志，可设置：

```dotenv
FITATLAS_RETRIEVAL_TRACE=true
```

修改后需要重启 FastAPI。链路日志包含用户查询和召回标题，只应在可信开发环境短期开启。

## 14. 关键实现位置

| 功能 | 文件 |
|---|---|
| 查询规范化、别名和中文分词 | `src/fitatlas/services/text.py` |
| 向量、关键词和 RRF 检索 | `src/fitatlas/services/retrieval.py` |
| 搜索 API | `src/fitatlas/api.py` |
| 搜索请求与响应模型 | `src/fitatlas/schemas.py` |
| 前端检索调试页面 | `frontend/src/App.tsx` |
| 检索参数 | `src/fitatlas/config.py` |
