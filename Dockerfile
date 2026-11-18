# chp-pi-ai Dockerfile
# 基于 Ubuntu 24.04 LTS 构建
#
# 构建方式：
#   1. docker build -t chp-pi-ai:local .
#   2. docker run -d -p 7180:7180 -v chp-pi-ai-data:/storage chp-pi-ai:local
#
# 注：后端仍兼容旧环境变量（TOGOSPACE_*、TOGO_PORT），
# 但新部署请统一用 CHP_PI_AI_* 前缀。

# ============================================
# Stage 1: 构建前端
# ============================================
FROM ubuntu:24.04 AS frontend-builder

# 安装 Node.js
RUN apt-get update && apt-get install -y \
    curl \
    ca-certificates \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build/frontend

# 复制前端代码（前端源码已并入主仓库）
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install

COPY frontend/ ./
RUN npm run build

# ============================================
# Stage 2: 构建 Pi Runtime（Node sidecar）
# ============================================
# 用 Node 22 构建：Pi SDK 要求 >= 22.19，不能用前端阶段的 Node 20。
# 基础镜像与最终镜像同为 Ubuntu 24.04：这样复制的 node 二进制与服务端 C 库一致，
# 避免 glibc 版本不匹配导致运行时才报错（node:22-bookworm 是 Debian 基础）。
FROM ubuntu:24.04 AS pi-runtime-builder

RUN apt-get update && apt-get install -y \
    curl \
    ca-certificates \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build/pi-runtime

# 先只复制清单，命中依赖层缓存
COPY pi-runtime/package.json pi-runtime/package-lock.json* ./
# 构建需要 typescript（devDependency），装全量后再裁剪，避免 npx 额外解析问题
RUN npm ci --ignore-scripts

COPY pi-runtime/tsconfig.json ./
COPY pi-runtime/src/ ./src/
RUN npm run build \
    # 裁掉构建依赖：最终镜像只需要能跑 dist/server.js 的生产依赖
    && npm prune --omit=dev \
    && test -f dist/server.js

# ============================================
# Stage 3: 最终镜像
# ============================================
FROM ubuntu:24.04

LABEL maintainer="chp-pi-ai maintainers"
LABEL description="chp-pi-ai - self-hosted multi-agent collaboration platform"

# 设置环境变量
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CHP_PI_AI_HOME=/opt/chp-pi-ai \
    STORAGE_ROOT=/storage \
    CHP_PI_AI_RUN_ENV=docker

# 安装 Python、常用开发工具和运行依赖（含 GitHub CLI）
RUN mkdir -p -m 755 /etc/apt/keyrings \
    && wget -qO- https://cli.github.com/packages/githubcli-archive-keyring.gpg \
       | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null \
    && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
       | tee /etc/apt/sources.list.d/github-cli.list > /dev/null \
    && apt-get update && apt-get install -y \
    python3 \
    python3-pip \
    python3-venv \
    curl \
    wget \
    ca-certificates \
    git \
    gh \
    openssh-client \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-chi-sim \
    tesseract-ocr-chi-tra \
    file \
    imagemagick \
    jq \
    tree \
    htop \
    zip \
    unzip \
    rsync \
    sqlite3 \
    net-tools \
    netcat-openbsd \
    dnsutils \
    iproute2 \
    iputils-ping \
    vim \
    nano \
    tini \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 工具包（markitdown 全格式支持：PDF、Word、PPT、Excel、音频、YouTube 等）
RUN pip3 install --break-system-packages \
    markitdown[all] \
    && rm -rf /root/.cache/pip

# 创建应用目录和数据目录
RUN mkdir -p ${CHP_PI_AI_HOME} ${STORAGE_ROOT}

WORKDIR ${CHP_PI_AI_HOME}

# 复制后端源代码
COPY src/ ${CHP_PI_AI_HOME}/src/

# 复制资源文件
COPY assets/ ${CHP_PI_AI_HOME}/assets/
COPY requirements.txt ${CHP_PI_AI_HOME}/requirements.txt

# 复制前端构建产物
COPY --from=frontend-builder /build/frontend/dist ${CHP_PI_AI_HOME}/assets/frontend

# Pi Runtime 产物：dist/ 与生产 node_modules（运行时由 Python 以子进程拉起）
COPY --from=pi-runtime-builder /usr/bin/node /opt/chp-pi-ai/runtime/bin/node
COPY --from=pi-runtime-builder /build/pi-runtime/dist ${CHP_PI_AI_HOME}/pi-runtime/dist
COPY --from=pi-runtime-builder /build/pi-runtime/node_modules ${CHP_PI_AI_HOME}/pi-runtime/node_modules
COPY pi-runtime/package.json ${CHP_PI_AI_HOME}/pi-runtime/package.json

# 显式指向镜像内置的 Node，避免依赖 PATH 里可能存在的其它版本
ENV CHP_PI_AI_NODE_BIN=/opt/chp-pi-ai/runtime/bin/node

# 创建 Python 虚拟环境并安装依赖
RUN python3 -m venv .venv \
    && .venv/bin/pip install --upgrade pip \
    && .venv/bin/pip install -r requirements.txt

# 创建默认配置文件
RUN mkdir -p ${STORAGE_ROOT} \
    && if [ ! -f ${STORAGE_ROOT}/setting.json ]; then \
        cp ${CHP_PI_AI_HOME}/assets/config_template.json ${STORAGE_ROOT}/setting.json; \
    fi

# 暴露端口
EXPOSE 7180

# 健康检查
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:7180/system/status.json || exit 1

# 启动命令（可通过 CHP_PI_AI_PORT 环境变量覆盖端口）
ENV CHP_PI_AI_PORT=7180
WORKDIR ${CHP_PI_AI_HOME}/src
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/bin/sh", "-c", "exec ../.venv/bin/python3 backend_main.py --config-dir /storage --port ${CHP_PI_AI_PORT} --ignore-pid"]