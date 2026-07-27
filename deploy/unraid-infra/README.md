# FitAtlas Unraid 基础设施

这套 Compose 只在 Unraid 上运行 PostgreSQL 17 + pgvector。FitAtlas API 可以继续运行在
开发机，也可以按 [Unraid API 镜像部署说明](../unraid-api/README.md) 从 GHCR 拉取并运行；
BGE-M3 继续由独立 TEI 容器提供。

## 在 Unraid 手动创建

在 Unraid 创建以下目录：

```text
/mnt/user/appdata/fitatlas/postgres
/mnt/user/appdata/fitatlas/compose/initdb
/mnt/user/backups/fitatlas
```

在 `/mnt/user/appdata/fitatlas/compose` 中手动创建三个文件：

1. 将本目录的 `compose.yaml` 内容复制进去；
2. 将 `.env.example` 复制为 `.env`，填写 Unraid 固定 IP 和强密码；
3. 将 `initdb/001-enable-vector.sql` 复制到对应子目录。

启动：

```bash
cd /mnt/user/appdata/fitatlas/compose
docker compose up -d
docker compose ps
docker compose logs --tail=100 postgres
```

验证扩展：

```bash
docker exec fitatlas-postgres psql -U fitatlas -d fitatlas \
  -c "SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';"
```

初始化 SQL 只会在 PostgreSQL 数据目录为空时自动执行。即使该脚本没有执行，FitAtlas 的 Alembic 初始迁移也会尝试创建 `vector` 扩展。

## 开发机连接

开发机项目根目录 `.env` 使用 Unraid 地址，而不是 Compose 内部主机名 `db`：

```dotenv
FITATLAS_DATABASE_URL=postgresql+asyncpg://fitatlas:你的密码@192.168.1.10:5432/fitatlas
FITATLAS_UPLOAD_DIR=./data/uploads
FITATLAS_EMBEDDING_PROVIDER=tei
FITATLAS_EMBEDDING_MODEL=BAAI/bge-m3
FITATLAS_EMBEDDING_BASE_URL=http://192.168.1.10:8088
FITATLAS_BACKGROUND_WORKER=true
```

首次连接后执行：

```powershell
uv run alembic upgrade head
uv run uvicorn fitatlas.main:app --reload
```

验证网络与数据库：

```powershell
Test-NetConnection 192.168.1.10 -Port 5432
uv run alembic current
```

如果密码包含 `@`、`:`、`/`、`#` 等字符，必须先进行 URL 编码；初次搭建时直接使用 URL 安全的随机字符最省事。

## 网络安全

- `UNRAID_IP` 必须填写 NAS 的固定局域网 IP，避免绑定所有接口。
- 路由器不得把 5432 转发到公网；不要通过反向代理暴露 PostgreSQL。
- 只允许可信局域网访问。若存在访客 VLAN、远程办公或不可信设备，应在 Unraid 防火墙中仅允许开发机 IP。
- PostgreSQL 使用 SCRAM 密码认证，但这不等于链路加密；跨公网或跨不可信网络应使用 WireGuard/Tailscale 或配置 PostgreSQL TLS。
- 不增加 Adminer/pgAdmin 容器。数据库管理可从开发机使用 DBeaver、DataGrip 或 `psql`，减少 NAS 暴露面。

## 备份

手动备份：

```bash
docker exec fitatlas-postgres pg_dump -U fitatlas -d fitatlas -Fc \
  -f /backups/fitatlas-$(date +%Y%m%d-%H%M%S).dump
```

检查备份：

```bash
docker exec fitatlas-postgres sh -c 'ls -lh /backups/*.dump'
```

数据库目录快照不能代替逻辑备份。至少保留定期 `pg_dump`，并把备份目录纳入 Unraid 的备份策略。

## 后续服务

当前基础设施为 PostgreSQL + pgvector 和独立 TEI；不要额外增加 Qdrant、Redis 或
Ollama。100–1000 篇语料阶段已经足够，只有实际评测或性能数据证明需要时再增加服务。
