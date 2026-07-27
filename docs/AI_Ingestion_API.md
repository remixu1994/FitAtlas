# FitAtlas AI Markdown 入库 API

本文定义供 AI 内容整理程序调用的 Markdown 入库接口。接口接收“整理后的 Markdown
文件 + 可追溯元数据”，由 FitAtlas 在后台完成文本提取、分块、Embedding、索引和发布。
调用方不能直接提交向量，也不能跳过处理流程把文档标记为 `published`。

## 1. 接口总览

| 项目 | 值 |
|---|---|
| 方法 | `POST` |
| 路径 | `/api/v1/ingestions` |
| Content-Type | `multipart/form-data`，由 HTTP 客户端自动生成 boundary |
| 鉴权 | `Authorization: Bearer <API_KEY>` |
| 幂等 | `Idempotency-Key: <唯一请求键>` |
| 文件 | 一个 UTF-8 编码的 `.md` 文件 |
| 元数据 | 名为 `metadata` 的 JSON 字符串表单字段 |
| 正常响应 | `202 Accepted` 或 `200 OK` |

运行服务后还可以查看机器可读的 OpenAPI：

- Swagger UI：`http://<fitatlas-host>:8000/docs`
- OpenAPI JSON：`http://<fitatlas-host>:8000/openapi.json`

## 2. 服务端配置

在 FitAtlas 的 `.env` 中设置一个足够长的随机密钥：

```dotenv
FITATLAS_INGESTION_API_KEY=replace-with-a-long-random-secret
```

没有配置该变量时，接口返回 `503 INGESTION_API_NOT_CONFIGURED`。该密钥只用于
`POST /api/v1/ingestions`；现有 React 工作台使用的
`POST /api/v1/documents` 保持不变。

## 3. multipart 请求

### 3.1 Header

```http
Authorization: Bearer replace-with-a-long-random-secret
Idempotency-Key: ai-curator:xhs-note-123:v1
```

`Idempotency-Key` 长度为 1–200，只允许字母、数字、点、下划线、冒号和横线。同一次
逻辑提交发生超时或网络中断时必须复用原键；内容或 metadata 改变时必须生成新键。

### 3.2 file part

- 字段名：`file`
- 文件扩展名：必须为 `.md`
- 编码：UTF-8，可带 BOM
- 最大尺寸：由 `FITATLAS_MAX_UPLOAD_MB` 控制，默认 25 MB
- 内容不能为空

建议 Markdown 使用清晰的 `# / ## / ###` 标题层级。标题路径会保留到 chunk 中，后续
引用可以定位到具体章节。不要在正文里嵌入 base64 图片、模型思考过程、抓取 Cookie 或
访问令牌。

### 3.3 metadata part

字段名必须是 `metadata`，值是一个完整 JSON 字符串：

```json
{
  "schema_version": "1.0",
  "external_system": "fitatlas-ai-curator",
  "external_id": "xiaohongshu:note-123",
  "producer": {
    "name": "fitatlas-ai-curator",
    "version": "1.2.0",
    "model": "example-model"
  },
  "source": {
    "platform": "小红书",
    "original_url": "https://example.com/note/123",
    "author": "原作者",
    "published_at": "2026-07-20",
    "copyright_note": "个人学习使用，保留原始来源"
  },
  "document": {
    "title": "卧推技术与肩部安全",
    "language": "zh-CN",
    "tags": ["卧推", "胸部", "肩部安全"]
  },
  "provenance": {
    "transformation": "ai_normalized",
    "notes": "根据人工提供的正文去噪、分节，未增加来源之外的事实"
  }
}
```

字段定义：

| 路径 | 必填 | 约束与含义 |
|---|---:|---|
| `schema_version` | 是 | 当前固定为 `"1.0"` |
| `external_system` | 是 | 调用方系统名；1–100 字符，只允许字母、数字、`._-` |
| `external_id` | 是 | 文档在调用方中的稳定 ID；1–200 字符，只允许字母、数字、`._:-` |
| `producer.name` | 是 | 生成或整理程序名称 |
| `producer.version` | 否 | 整理程序版本 |
| `producer.run_id` | 否 | 调用方本次 AI 工作流或批次的追踪 ID |
| `producer.model` | 否 | 实际使用的 AI 模型 |
| `producer.prompt_version` | 否 | 整理提示词或模板版本 |
| `source.platform` | 是 | 原始来源平台，例如小红书、抖音、书籍、个人笔记 |
| `source.original_url` | 否 | 只接受 `http` 或 `https` URL |
| `source.author` | 否 | 原作者或发布者 |
| `source.published_at` | 否 | `YYYY-MM-DD`，不能晚于服务器当天 |
| `source.copyright_note` | 否 | 授权范围或个人学习用途说明 |
| `document.title` | 是 | 整理后文档标题 |
| `document.language` | 否 | 默认 `zh-CN` |
| `document.tags` | 否 | 最多 30 个；单个最长 50 字符；服务端去空白、空值和重复项 |
| `provenance.transformation` | 否 | 默认 `ai_normalized` |
| `provenance.source_content_sha256` | 否 | 整理前原始正文的 64 位 SHA-256 |
| `provenance.notes` | 否 | 整理规则、人工复核情况或局限性 |

metadata 使用严格模式：出现契约之外的字段也会返回 `422`，防止调用方拼错字段后被
静默忽略。

## 4. 调用示例

### 4.1 curl

先把 metadata 保存为单行 JSON，或由程序直接序列化：

```bash
curl -X POST "http://localhost:8000/api/v1/ingestions" \
  -H "Authorization: Bearer ${FITATLAS_INGESTION_API_KEY}" \
  -H "Idempotency-Key: ai-curator:xhs-note-123:v1" \
  -F "file=@bench-press.md;type=text/markdown" \
  -F 'metadata={"schema_version":"1.0","external_system":"fitatlas-ai-curator","external_id":"xiaohongshu:note-123","producer":{"name":"fitatlas-ai-curator","version":"1.2.0","model":"example-model"},"source":{"platform":"小红书","original_url":"https://example.com/note/123","author":"原作者","copyright_note":"个人学习使用"},"document":{"title":"卧推技术与肩部安全","language":"zh-CN","tags":["卧推","胸部"]},"provenance":{"transformation":"ai_normalized"}}'
```

Windows PowerShell 里建议调用 `curl.exe`，避免旧版 PowerShell 的 `curl` 别名行为。

### 4.2 Python

```python
import json
import uuid
from pathlib import Path

import httpx

metadata = {
    "schema_version": "1.0",
    "external_system": "fitatlas-ai-curator",
    "external_id": "xiaohongshu:note-123",
    "producer": {
        "name": "fitatlas-ai-curator",
        "version": "1.2.0",
        "model": "example-model",
    },
    "source": {
        "platform": "小红书",
        "original_url": "https://example.com/note/123",
        "author": "原作者",
        "copyright_note": "个人学习使用",
    },
    "document": {
        "title": "卧推技术与肩部安全",
        "language": "zh-CN",
        "tags": ["卧推", "胸部"],
    },
    "provenance": {"transformation": "ai_normalized"},
}

with Path("bench-press.md").open("rb") as markdown:
    response = httpx.post(
        "http://localhost:8000/api/v1/ingestions",
        headers={
            "Authorization": "Bearer replace-with-the-real-key",
            "Idempotency-Key": str(uuid.uuid4()),
        },
        files={"file": ("bench-press.md", markdown, "text/markdown")},
        data={"metadata": json.dumps(metadata, ensure_ascii=False)},
        timeout=30,
    )

response.raise_for_status()
print(response.json())
```

## 5. 成功响应与状态查询

创建新文档或更新已有文档时返回 `202 Accepted`：

```json
{
  "request_id": "a6cc8027-5cda-472e-a43e-624f292ac02b",
  "document_id": "94867240-7c89-4a7f-9996-bec6fe3b3d8c",
  "job_id": "f9c70a90-5013-4f1e-b838-b28e3118ad19",
  "operation": "created",
  "status": "queued",
  "content_sha256": "d6c5...64位摘要...",
  "status_url": "/api/v1/ingestion-jobs/f9c70a90-5013-4f1e-b838-b28e3118ad19"
}
```

`operation` 的含义：

| 值 | 含义 |
|---|---|
| `created` | 该 external identity 首次出现，已创建文档和任务 |
| `updated` | external identity 已存在但文件内容变化，已更新文档并创建新任务 |
| `unchanged` | 文件 SHA-256 与现有文档一致，没有重复创建文档 |

通过响应中的 `status_url` 轮询任务：

```bash
curl "http://localhost:8000/api/v1/ingestion-jobs/JOB_ID"
```

任务通常按以下阶段推进：

```text
queued → extracting → chunking → embedding → indexing → published
```

最终成功响应中 `status` 为 `succeeded`、`stage` 为 `published`。失败时 `status` 为
`failed`，`error` 提供失败原因。轮询建议从 1 秒开始并指数退避到 5 秒，不要高频请求。

## 6. 幂等、去重和更新规则

系统使用两组不同标识：

1. `Idempotency-Key` 标识“一次 HTTP 逻辑请求”，解决超时后的安全重试。
2. `(external_system, external_id)` 标识“一份外部业务文档”，解决后续内容更新。

处理规则：

| 场景 | HTTP | operation | 行为 |
|---|---:|---|---|
| 新 external identity | 202 | `created` | 创建文档与 queued 任务 |
| 原请求同键、同文件、同 metadata 重试 | 与首次相同 | 与首次相同 | 原样重放首次响应 |
| 原请求同键，但文件或 metadata 不同 | 409 | 无 | `IDEMPOTENCY_CONFLICT` |
| 新键、同 external identity、同文件 | 200 | `unchanged` | 不创建新任务 |
| 同上，但旧任务仍在运行 | 202 | `unchanged` | 返回当前活动 `job_id` |
| 新键、同 external identity、文件变化 | 202 | `updated` | 更新文档并重新入库 |
| 文件变化，但该文档已有活动任务 | 409 | 无 | `INGESTION_IN_PROGRESS` |
| 相同文件内容已属于另一个 external identity | 409 | 无 | `CONTENT_DUPLICATE` |

因此调用方不应把当前时间直接放进 metadata；否则同一次业务请求重试时 JSON 变化，会
触发幂等冲突。

## 7. 错误响应

业务校验错误采用 FastAPI 的 `detail` 包装：

```json
{
  "detail": {
    "code": "INVALID_MARKDOWN_ENCODING",
    "detail": "Markdown 文件必须使用 UTF-8 编码"
  }
}
```

metadata 字段校验还会返回 `errors` 数组：

```json
{
  "detail": {
    "code": "VALIDATION_ERROR",
    "detail": "metadata JSON 不符合接口契约",
    "errors": [
      {
        "field": "source.platform",
        "message": "Field required",
        "type": "missing"
      }
    ]
  }
}
```

| HTTP | code | 常见原因 | 调用方策略 |
|---:|---|---|---|
| 401 | `UNAUTHORIZED` | Bearer Key 缺失或错误 | 修复配置，不盲目重试 |
| 409 | `IDEMPOTENCY_CONFLICT` | 同一幂等键对应了不同请求 | 检查调用逻辑；新内容使用新键 |
| 409 | `INGESTION_IN_PROGRESS` | 同一外部文档正在处理 | 轮询原任务后再更新 |
| 409 | `CONTENT_DUPLICATE` | 内容已属于另一文档 | 合并外部标识或停止重复提交 |
| 409 | `INGESTION_CONFLICT` | 并发请求触发唯一约束 | 读取原请求结果或换正确幂等键 |
| 413 | `CONTENT_TOO_LARGE` | 超过上传上限 | 缩小单文档，不要客户端自行分向量 |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | 不是 `.md` 文件 | 转换为 UTF-8 Markdown |
| 422 | `VALIDATION_ERROR` | metadata JSON 不符合契约 | 按 `errors` 修复字段 |
| 422 | `INVALID_SOURCE_URL` | 原始链接不是 HTTP(S) | 修正或省略链接 |
| 422 | `INVALID_PUBLISHED_AT` | 发布时间晚于服务器当天 | 修正日期 |
| 422 | `INVALID_MARKDOWN_ENCODING` | 文件不是 UTF-8 | 转码后使用新幂等键 |
| 422 | `EMPTY_CONTENT` | 文件无有效正文 | 补充内容 |
| 503 | `INGESTION_API_NOT_CONFIGURED` | 服务端未配置 API Key | 联系服务维护者 |

只对网络错误、`502/503/504` 等临时故障使用同一个 `Idempotency-Key` 重试。对
`4xx` 校验错误先修复请求；修复后的请求应使用新键。

## 8. AI 整理程序的推荐流程

```text
取得已获授权的素材
  → 保留原平台、链接、作者和版权备注
  → 去除页面导航、广告和无关控件文本
  → 不改变事实含义地整理 Markdown 标题层级
  → 生成稳定 external identity 与 metadata
  → POST /api/v1/ingestions
  → 保存 request_id/document_id/job_id
  → 轮询 ingestion job
  → published 后执行检索抽查
```

AI 整理程序必须区分“原文事实”和“整理过程”。不确定的结论不要补写；涉及伤痛、
疾病或康复时应保留原始上下文，不能把模型生成内容包装成医疗诊断。
