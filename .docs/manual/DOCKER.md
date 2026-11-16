# Docker 部署指南

> 状态：current（面向用户的操作手册）

## 快速启动

本仓不发布预构建镜像，镜像由自己构建（构建过程内含前端 `npm run build`，无需本地先装 Node）：

```bash
# 1. 构建镜像
docker build -t chp-pi-ai:local .

# 2. 创建数据目录
mkdir -p ~/chp-pi-ai-data

# 3. 启动容器
docker run -d \
  --name chp-pi-ai \
  -p 7180:7180 \
  -v ~/chp-pi-ai-data:/storage \
  chp-pi-ai:local
```

启动后访问：http://localhost:7180

## 数据目录

容器内使用 `/storage` 存储所有运行数据。Docker 容器的文件系统是临时的，`-v ~/chp-pi-ai-data:/storage` 将本地目录挂载到容器内，保证数据在容器删除后不丢失。

目录结构：

```text
~/chp-pi-ai-data/
├── setting.json        # 运行配置
├── data/               # SQLite 数据库
├── logs/               # 日志文件
└── workspace/          # Agent 工作目录
```

首次启动时，容器会自动生成默认配置。如需自定义，可在启动前将 `setting.json` 放入目录：

```bash
cp /path/to/your/setting.json ~/chp-pi-ai-data/setting.json
```

配置文件格式参考 `assets/docs/setting.README.md`。

## 环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `CHP_PI_AI_PORT` | 监听端口 | `7180` |
| `STORAGE_ROOT` | 运行数据目录 | `/storage` |
| `TZ` | 时区 | `Asia/Shanghai` |

## 常用操作

```bash
# 查看日志
docker logs -f chp-pi-ai

# 查看健康状态
docker inspect --format='{{.State.Health.Status}}' chp-pi-ai

# 停止并删除容器
docker stop chp-pi-ai && docker rm chp-pi-ai
```

## 更新

镜像没有远端版本可拉，更新方式是重新构建 + 用相同参数重启（数据目录不变，数据不丢失）：

```bash
git pull                       # 拉取代码更新
docker build -t chp-pi-ai:local .

docker stop chp-pi-ai && docker rm chp-pi-ai
docker run -d \
  --name chp-pi-ai \
  -p 7180:7180 \
  -v ~/chp-pi-ai-data:/storage \
  chp-pi-ai:local
```

## 自定义构建参数

```bash
docker build \
  --build-arg PYTHON_VERSION=3.12 \
  --build-arg NODE_VERSION=20 \
  -t chp-pi-ai:custom .
```

## 在容器内使用 Agent 沙盒

Agent 的 Docker 沙盒需要宿主机 Docker socket。若要让 Agent 自建容器，启动时追加：

```bash
-v /var/run/docker.sock:/var/run/docker.sock
```

这会给予容器内进程宿主机 Docker 权限，请自行评估隔离范围。
