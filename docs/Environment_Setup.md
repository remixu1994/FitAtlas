# FitAtlas 环境搭建与部署

本文覆盖 Windows 11 开发机和 x86/16 GB 以上的 Unraid NAS。完整本地环境可使用
Docker Compose；Unraid 也可以直接从 GHCR 拉取 GitHub Actions 构建的 API 镜像。

如果只希望在 Unraid 运行数据库、在开发机运行 FitAtlas，请直接使用 [`deploy/unraid-infra`](../deploy/unraid-infra/README.md)。该模式无需在 Unraid Clone 项目，只需手动复制 Compose、`.env` 和初始化 SQL。

如果希望把 FitAtlas API 也部署到 Unraid，而且不 Clone 项目，参见
[GitHub GHCR 镜像与 Unraid API 部署](../deploy/unraid-api/README.md)。

## 1. 前置条件

### Windows 开发机

1. 安装 [Python 3.12](https://www.python.org/downloads/)；安装器中勾选 `Add Python to PATH`。
2. 安装 Node.js 24 LTS（包含 npm），用于 React 前端开发和生产构建。
3. 安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)：

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

4. 安装 Docker Desktop，启用 WSL 2 backend，并确认 Docker Compose 可用。
5. 验证：

   ```powershell
   python --version
   node --version
   npm --version
   uv --version
   docker version
   docker compose version
   ```

Python 必须是 3.12.x。Node.js 只参与前端开发和镜像构建，Unraid 运行容器时不需要单独安装。BGE-M3 首次加载需要下载数 GB 模型文件，请保证磁盘空间和网络可用。

### Unraid

- 开启 Docker 服务和 Compose Manager 插件，或在终端使用 Docker Compose plugin。
- 建议为 FitAtlas 创建 `/mnt/user/appdata/fitatlas/`，至少预留 20 GB。
- NAS 时间与时区应正确；建议固定局域网地址。
- Embedding 由 NAS 上的独立 TEI 服务提供；模型缓存只需要持久化在 TEI 容器。

## 2. Windows 五分钟启动

在仓库根目录执行：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`，至少修改：

```dotenv
POSTGRES_PASSWORD=一个足够长的随机密码
FITATLAS_DATABASE_URL=postgresql+asyncpg://fitatlas:同一个密码@db:5432/fitatlas
FITATLAS_INGESTION_API_KEY=一个单独生成的长随机密钥
```

启动并查看状态：

```powershell
docker compose up -d --build
docker compose ps
docker compose logs -f app
```

首次启动会执行数据库迁移，并在第一次入库/检索时下载 BGE-M3。访问：

- 工作台：<http://localhost:8000>
- OpenAPI：<http://localhost:8000/docs>
- 就绪检查：<http://localhost:8000/health/ready>

停止服务不会删除数据：

```powershell
docker compose down
```

不要使用 `docker compose down -v`，否则命名卷或未来新增卷可能被删除。

## 3. 本机代码开发

如果需要在容器外运行测试和 API：

```powershell
uv sync --extra dev
Copy-Item .env.example .env
uv run pytest
uv run ruff check .
Set-Location frontend
npm install
npm run typecheck
Set-Location ..
```

数据库仍可由 Compose 提供。由于 `db` 主机名只在 Compose 网络内有效，将本机 `.env` 中连接串改为：

```dotenv
FITATLAS_DATABASE_URL=postgresql+asyncpg://fitatlas:密码@localhost:5432/fitatlas
```

默认 Compose 不向宿主机开放数据库端口。若确实需要容器外调试，可在本机专用 override 文件中临时添加 `5432:5432`，不要把该配置用于 NAS 或公网环境。

执行迁移并启动 API（终端一）：

```powershell
uv run alembic upgrade head
uv run uvicorn fitatlas.main:app --reload
```

启动 React 开发服务器（终端二）：

```powershell
Set-Location frontend
npm run dev
```

访问 <http://localhost:5173>。Vite 会把 `/api`、`/health`、`/docs` 和 `/openapi.json` 代理到本机 8000 端口。生产部署不运行 Vite：Dockerfile 先执行 `npm ci && npm run build`，再将产物复制到 Python 镜像，由 FastAPI 同源托管。

Windows 直接运行 Python 时，上传目录必须使用 Windows 可写路径，不要沿用容器内的
`/data/uploads`：

```dotenv
FITATLAS_UPLOAD_DIR=D:/GitHub/FitAtlas/data/uploads
```

Docker/Compose 容器中仍使用 `/data/uploads`，并通过 volume 映射到宿主机持久化目录。

## 4. 配置 LLM

不配置 LLM 也能入库、检索，并在聊天页返回相关引用片段。要生成完整回答，在 `.env` 中填写 OpenAI-compatible 服务：

```dotenv
FITATLAS_LLM_BASE_URL=https://your-provider.example/v1
FITATLAS_LLM_API_KEY=your-secret
FITATLAS_LLM_MODEL=your-chat-model
```

对于本地兼容服务，将 Base URL 指向 NAS/局域网中的服务地址。容器内的 `localhost` 指 FitAtlas 容器自身，不能代表 Unraid 宿主机。

常用 RAG 参数：

```dotenv
FITATLAS_VECTOR_CANDIDATES=20
FITATLAS_KEYWORD_CANDIDATES=20
FITATLAS_CONTEXT_LIMIT=8
FITATLAS_MIN_VECTOR_SIMILARITY=0.40
```

修改 `FITATLAS_EMBEDDING_MODEL` 后必须对已有文档重新索引；不同维度的模型还需要数据库迁移，第一版数据库列固定为 1024 维。

### 4.1 使用 NAS 上的 TEI

如果 Unraid 已运行 BGE-M3 的 Hugging Face Text Embeddings Inference 容器，本地 Python
应用不再下载或加载模型，只负责入库、检索和问答编排。在 `.env` 中配置：

```dotenv
FITATLAS_EMBEDDING_PROVIDER=tei
FITATLAS_EMBEDDING_MODEL=BAAI/bge-m3
FITATLAS_EMBEDDING_BASE_URL=http://192.168.31.13:8088
FITATLAS_EMBEDDING_TIMEOUT_SECONDS=120
FITATLAS_EMBEDDING_DIMENSIONS=1024
FITATLAS_EMBEDDING_BATCH_SIZE=8
```

`EMBEDDING_BASE_URL` 填服务根地址，不要附加 `/embed`。应用会调用 `POST /embed`，并将批大小
限制在 32 以内以兼容 TEI 的默认客户端批处理限制。若 TEI 配置了 `--api-key`，还需设置
`FITATLAS_EMBEDDING_API_KEY`。

切换前可直接验证服务：

```bash
curl http://192.168.31.13:8088/embed \
  -H "Content-Type: application/json" \
  -d '{"inputs":["罗马尼亚硬拉主要训练哪些肌群？"]}'
```

返回值应是外层数量与输入一致、每个向量 1024 维的二维数组。同一知识库不能混用本地和远程
不同模型版本产生的向量；切换模型、revision 或 pooling 后应执行全量重建索引。

## 5. Unraid 部署

### 5.1 目录

```text
/mnt/user/appdata/fitatlas/
├── postgres/
└── project/
```

将仓库放入 `project`，在 `.env` 中配置 PostgreSQL 绝对宿主机目录：

```dotenv
FITATLAS_POSTGRES_DIR=/mnt/user/appdata/fitatlas/postgres
FITATLAS_BIND_ADDRESS=0.0.0.0
FITATLAS_PORT=8000
POSTGRES_PASSWORD=替换为随机密码
```

默认 Compose 对 uploads 使用 Docker named volume，使卷继承镜像内
`fitatlas` 用户的目录权限，避免 Linux bind mount 覆盖镜像内 `chown`。如果需要直接
访问宿主机目录，请参照
[Unraid API 镜像部署说明](../deploy/unraid-api/README.md)设置 UID/GID 与权限。

### 5.2 启动

```bash
cd /mnt/user/appdata/fitatlas/project
docker compose pull
docker compose build --pull
docker compose up -d
docker compose ps
```

浏览器访问 `http://NAS局域网地址:8000`。数据库容器没有宿主机端口，不应从局域网直接访问。

### 5.3 TEI 预热

模型下载、加载和预热由独立 TEI 容器负责。FitAtlas API 只调用 TEI 的 `/embed`，
重建 API 镜像不会下载模型。批量导入前可先调用一次 TEI `/embed` 验证模型已就绪。

## 6. 反向代理与安全

- 第一版没有登录功能，仅允许可信局域网访问。
- 如果通过 Unraid 反向代理开放，必须先增加身份认证、HTTPS、请求大小限制和速率限制。
- 不要映射 PostgreSQL 的 5432 端口。
- `.env` 权限应仅限管理员；不要在日志或截图中暴露 Key。
- 上传的原始素材可能有版权，仅导入获得授权或个人学习允许使用的内容。

## 7. 备份与恢复

### 数据分级

| 目录 | 重要性 | 处理 |
|---|---|---|
| `postgres` | 关键 | 每日数据库逻辑备份 + 定期目录快照 |
| `uploads` | 关键 | 与数据库备份保持同一时间点 |
| TEI 模型缓存 | 可重建 | 由 TEI 容器独立管理，可不备份 |
| `.env` | 机密 | 加密离线备份 |

逻辑备份示例：

```bash
docker compose exec -T db pg_dump -U fitatlas -d fitatlas -Fc > fitatlas.dump
```

恢复前先停止应用，避免写入：

```bash
docker compose stop app
docker compose exec -T db pg_restore -U fitatlas -d fitatlas --clean --if-exists < fitatlas.dump
docker compose start app
```

恢复后检查 `/health/ready`，随机打开一条引用，并对一份文档执行重新索引验证原始文件挂载正常。

## 8. 升级

1. 同时备份数据库、uploads 和 `.env`。
2. 拉取代码并查看迁移说明。
3. 构建新镜像：`docker compose build --pull`。
4. 启动：`docker compose up -d`；应用启动时自动执行 `alembic upgrade head`。
5. 验证健康检查、文档数量、检索和引用。

容器镜像与 Python 依赖已固定版本。升级依赖必须先在开发环境运行测试和评测集。

## 9. 常见故障

### 应用一直 unhealthy

```bash
docker compose logs --tail=200 app
docker compose logs --tail=100 db
```

常见原因是数据库密码不一致、目录权限不足或迁移失败。

### 入库任务失败

- `PDF 中没有可提取文本`：这是扫描版 PDF，先在外部执行 OCR 再上传。
- `Permission denied`：确认 uploads 目录允许容器用户写入。
- TEI 请求失败：检查 `FITATLAS_EMBEDDING_BASE_URL`、TEI `/health` 和 TEI 容器日志。
- TEI 资源不足：降低 `FITATLAS_EMBEDDING_BATCH_SIZE`，并观察 TEI 容器的 CPU 和内存。

### 查询很慢

第一次查询可能等待 TEI 预热；后续仍慢时分别记录 TEI 请求与 PostgreSQL 查询时延。
不要立即更换数据库，先确认 TEI 状态、HNSW 索引并适当降低候选数。

### 修改模型后向量报维度错误

当前 schema 固定 1024 维，只能直接使用输出维度相同的模型。更换维度必须创建迁移、清空并重建所有 chunk 向量。
