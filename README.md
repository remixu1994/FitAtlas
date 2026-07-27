# FitAtlas

FitAtlas 是一个可追溯的健身领域 RAG 知识库。它把 Markdown、TXT 和文本型 PDF 转换为可检索的知识片段，使用 BGE-M3、PostgreSQL 全文检索与 pgvector 提供中文友好的混合检索，并通过 OpenAI-compatible LLM 输出带来源引用的回答。工作台使用 React、TypeScript 与 Vite 构建。

## 能做什么

- 人工导入抖音、小红书、书籍或课程的合规整理文本；
- 保留原链接、作者、平台、PDF 页码和标题路径；
- 查看向量、关键词和 RRF 融合排名；
- 在没有 LLM Key 时直接返回相关证据；
- 在 Windows 开发，在 x86 Unraid NAS 上用 Compose 部署。

## 五分钟启动

需要 Docker Desktop 或 Docker Engine + Compose：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`，将 `POSTGRES_PASSWORD` 和数据库连接串中的密码设为相同的强密码，然后：

```powershell
docker compose up -d --build
docker compose ps
```

打开：

- 工作台：<http://localhost:8000>
- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health/ready>

默认在 FitAtlas 进程中加载 `BAAI/bge-m3`，首次检索或入库需要下载模型。也可以把
`FITATLAS_EMBEDDING_PROVIDER` 设为 `tei`，通过局域网复用 NAS 上的 Hugging Face
Text Embeddings Inference 服务。未配置 LLM 时聊天会返回最相关的引用片段。

## 最小 API 示例

React 工作台使用下面的人工上传接口：

```bash
curl -X POST http://localhost:8000/api/v1/documents \
  -F "file=@exercise-guide.md" \
  -F "title=罗马尼亚硬拉动作指南" \
  -F "platform=个人笔记" \
  -F "tags=硬拉,臀腿,技术"
```

AI 整理程序上传 Markdown 时使用带 Bearer Key、幂等键和 JSON metadata 的
`POST /api/v1/ingestions`，完整请求示例和更新语义参见
[AI Markdown 入库 API](docs/AI_Ingestion_API.md)。

取得 `job_id` 后查询处理状态：

```bash
curl http://localhost:8000/api/v1/ingestion-jobs/JOB_ID
```

检索：

```bash
curl -X POST http://localhost:8000/api/v1/search \
  -H "Content-Type: application/json" \
  -d '{"query":"RDL 时如何保持脊柱中立？","limit":5}'
```

## 文档

- [概要架构设计](FitAtlas_Architecture_Design.md)
- [环境搭建与 Unraid 部署](docs/Environment_Setup.md)
- [系统运行流程](docs/Runtime_Workflow.md)
- [PostgreSQL 数据库设计](docs/PostgreSQL_Design.md)
- [AI Markdown 入库 API](docs/AI_Ingestion_API.md)
- [检索调试指南](docs/Retrieval_Debugging.md)
- [Embedding 设计](docs/Embedding_Design.md)
- [技术开发文档](docs/Technical_Development.md)
- [GitHub GHCR 镜像与 Unraid API 部署](deploy/unraid-api/README.md)
- [Unraid 仅部署 PostgreSQL/pgvector](deploy/unraid-infra/README.md)

## 开发验证

```powershell
uv sync --extra dev
uv run pytest
uv run ruff check .
cd frontend
npm install
npm run typecheck
npm run build
```

本地联调时分别运行 `uv run uvicorn fitatlas.main:app --reload` 和 `npm run dev`，浏览器访问 <http://localhost:5173>。生产镜像会在构建阶段生成前端静态文件，并由 FastAPI 在 8000 端口统一提供。

导入覆盖评测主题的资料后：

```powershell
uv run fitatlas-eval --api-url http://localhost:8000
```

## 安全与内容边界

第一版没有工作台用户体系，只能部署在可信局域网；面向自动化程序的 AI Markdown
入库接口单独使用 Bearer API Key。系统不抓取或绕过抖音、小红书等平台限制，导入者
负责确认素材授权。健身问答不构成医疗诊断，持续疼痛、受伤或疾病问题应咨询合格专业人员。
