# FitAtlas API 镜像部署到 Unraid

FitAtlas API 由 GitHub Actions 构建并发布到：

```text
ghcr.io/remixu1994/fitatlas-api
```

不需要在 Unraid Clone Git 仓库。容器启动时会先执行 Alembic 数据库迁移，然后启动
FastAPI；镜像同时包含已经构建完成的 React 工作台。

## 1. 选择镜像标签

| 标签 | 示例 | 用途 |
|---|---|---|
| 主分支 | `main` | 跟随 main 的日常部署 |
| 版本 | `1.0.0`、`1.0` | 推荐用于稳定部署和回滚 |
| 提交 | `sha-a1b2c3d` | 精确锁定某次构建 |

生产部署不使用 `latest`。当前镜像只构建 `linux/amd64`，适用于本项目的 x86 Unraid。

## 2. GHCR 可见性

首次发布后，在 GitHub 仓库或个人 Packages 页面找到 `fitatlas-api`：

- 如果设置为 Public，Unraid 可以直接拉取。
- 如果保持 Private，需要在 GitHub 创建一个只含 `read:packages` 的 classic PAT，然后在
  Unraid Terminal 登录一次：

  ```bash
  read -s GHCR_TOKEN
  echo "$GHCR_TOKEN" | docker login ghcr.io -u remixu1994 --password-stdin
  unset GHCR_TOKEN
  ```

GitHub Actions 发布镜像不需要这个 PAT，它使用仓库自动生成的 `GITHUB_TOKEN`。

## 3. Unraid 创建目录

```bash
mkdir -p /mnt/user/appdata/fitatlas/uploads
mkdir -p /mnt/user/appdata/fitatlas/model-cache
chown -R 10001:10001 /mnt/user/appdata/fitatlas/uploads
chown -R 10001:10001 /mnt/user/appdata/fitatlas/model-cache
```

使用远程 TEI 时通常不会写入模型缓存，但保留目录可方便以后切换本地 Embedding。
GHCR 镜像默认以 UID/GID `10001:10001` 运行；上面的 ownership 设置确保 bind mount
不会覆盖镜像内权限后导致上传失败。

## 4. 在 Unraid Docker 页面添加容器

选择 **Docker → Add Container**：

| Unraid 字段 | 建议值 |
|---|---|
| Name | `fitatlas-api` |
| Repository | `ghcr.io/remixu1994/fitatlas-api:main` |
| Network Type | `Bridge` |
| Console shell command | `Shell` |
| WebUI | `http://[IP]:[PORT:8000]/` |
| Container Port | `8000` |
| Host Port | `8000` |
| Path | `/mnt/user/appdata/fitatlas/uploads` → `/data/uploads`，Read/Write |
| Path（可选） | `/mnt/user/appdata/fitatlas/model-cache` → `/models/huggingface`，Read/Write |

如果 8000 已占用，可以只把 Host Port 改为其他端口，例如 `8001`，Container Port
仍保持 `8000`。

## 5. 配置环境变量

在容器模板中逐项添加 Variable。下列值与当前 NAS 基础设施匹配，其中密码和 API Key
必须替换为真实值：

```dotenv
FITATLAS_ENV=production
FITATLAS_DATABASE_URL=postgresql+asyncpg://xymhao:URL编码后的数据库密码@192.168.31.13:5434/fitatlas
FITATLAS_UPLOAD_DIR=/data/uploads
FITATLAS_BACKGROUND_WORKER=true

FITATLAS_EMBEDDING_PROVIDER=tei
FITATLAS_EMBEDDING_BASE_URL=http://192.168.31.13:8088
FITATLAS_EMBEDDING_MODEL=BAAI/bge-m3
FITATLAS_EMBEDDING_DIMENSIONS=1024
FITATLAS_EMBEDDING_BATCH_SIZE=8
FITATLAS_EMBEDDING_TIMEOUT_SECONDS=120

FITATLAS_INGESTION_API_KEY=单独生成的长随机密钥
```

可选的 LLM 配置：

```dotenv
FITATLAS_LLM_BASE_URL=https://your-openai-compatible-host/v1
FITATLAS_LLM_MODEL=your-model
FITATLAS_LLM_API_KEY=your-secret
```

注意：

- 数据库和 TEI 都在 NAS 上时，容器内不要填写 `localhost`；`localhost` 指 API
  容器自身。继续使用 NAS 固定地址 `192.168.31.13`。
- 数据库密码如果包含 `@`、`:`、`/`、`#`、`%` 等字符，连接串中必须进行 URL 编码。
- API Key 和数据库密码只放在 Unraid 容器变量中，不写入镜像或 GitHub 仓库。

## 6. 启动验证

容器第一次启动会自动运行：

```text
alembic upgrade head
→ uvicorn fitatlas.main:app --host 0.0.0.0 --port 8000
```

查看日志：

```bash
docker logs --tail=200 fitatlas-api
```

验证：

```bash
curl -f http://192.168.31.13:8000/health/live
curl -f http://192.168.31.13:8000/health/ready
```

浏览器入口：

- 工作台：`http://192.168.31.13:8000/`
- Swagger：`http://192.168.31.13:8000/docs`
- OpenAPI：`http://192.168.31.13:8000/openapi.json`

## 7. 更新与回滚

使用 `main` 标签时，在 Unraid Docker 页面选择 **Check for Updates → Update**，或对容器
执行 **Force Update**，让 Unraid 拉取最新 digest。

更稳妥的发布方式是：

1. Git 创建并推送版本标签，例如 `v0.2.0`。
2. 等待 GitHub Actions 发布 `:0.2.0`。
3. 把 Unraid Repository 改为
   `ghcr.io/remixu1994/fitatlas-api:0.2.0`。
4. 需要回滚时改回上一个版本标签并重新 Apply。

数据库迁移会在新容器启动时自动执行。升级前仍应先备份 PostgreSQL；应用镜像回滚不等于
数据库自动降级。

## 8. 常见问题

### `denied: denied`

GHCR 包仍是 Private，且 Unraid 尚未登录，或 PAT 缺少 `read:packages`。

### 容器不断重启

查看 `docker logs fitatlas-api`。最常见原因是数据库连接串错误、密码未 URL 编码、
PostgreSQL 尚未就绪，或迁移失败。

### `/health/live` 正常但 `/health/ready` 失败

API 进程已启动，但 PostgreSQL 不可用。检查 `192.168.31.13:5434`、数据库用户名、
密码和防火墙。

### 入库卡在 embedding

检查 TEI：

```bash
curl -f http://192.168.31.13:8088/health
docker logs --tail=200 tei
```
