# Hermes Agent + NapCatQQ 个人分支

基于 [Hermes Agent](https://github.com/NousResearch/hermes-agent)，集成 NapCat (OneBot v11) QQ 适配器。

## 与原版差异

### NapCat 平台适配器 (`gateway/platforms/napcat/`)

通过 OneBot v11 HTTP 协议连接 NapCatQQ，支持私聊和群聊。

**环境变量：**

| 变量 | 必填 | 说明 |
|------|------|------|
| `NAPCAT_URL` | 是 | NapCat HTTP API 地址，如 `http://napcat:3000` |
| `NAPCAT_TOKEN` | 推荐 | NapCat HTTP API access token |
| `NAPCAT_WEBHOOK_HOST` | 否 | Hermes webhook 监听地址，默认 `0.0.0.0` |
| `NAPCAT_WEBHOOK_PORT` | 否 | Hermes webhook 端口，默认 `8880` |
| `NAPCAT_ALLOWED_USERS` | 否 | 私聊白名单，逗号分隔 QQ 号 |
| `NAPCAT_ALLOW_ALL_USERS` | 否 | 设为 `true` 放行所有私聊 |
| `NAPCAT_GROUP_ALLOWED_USERS` | 否 | 群聊白名单，逗号分隔群号 |

### 其他小修

- **Dockerfile** — Playwright 安装后清理残留的 `/var/lib/apt/lists/*`，修复容器运行时 apt 锁权限报错
- **DeepSeek API 地址** — 顺手改了 `https://api.deepseek.com/v1` → `https://api.deepseek.com`，`hermes model` 向导的地址是对的

## 所有修改文件

| 文件 | 改动 |
|------|------|
| `gateway/platforms/napcat/` | **新增** — NapCat 适配器完整实现 |
| `gateway/config.py` | NapCat 平台注册、env→config 桥接 |
| `gateway/run.py` | NapCat 适配器实例化 |
| `gateway/authz_mixin.py` | NapCat 加入授权映射表 |
| `gateway/pairing.py` | NapCat DM 配对支持 |
| `hermes_cli/platforms.py` | NapCat 平台枚举 |
| `hermes_cli/tools_config.py` | `hermes-napcat` 工具预设 |
| `toolsets.py` | NapCat 工具集定义 |
| `agent/prompt_builder.py` | NapCat 平台提示词注入 |
| `Dockerfile` | Playwright 后清理 apt lists |

## Docker Compose 示例

```yaml
services:
  napcat:
    image: mlikiowa/napcat-docker:latest
    container_name: napcat
    restart: unless-stopped
    ports:
      - "6099:6099"   # Web UI
      - "3000:3000"   # OneBot HTTP API (0.0.0.0 + token 绑定)
    volumes:
      - ./napcat-data/config:/app/napcat/config
      - ./napcat-data/QQ:/app/.config/QQ
    environment:
      - NAPCAT_UID=1000
      - NAPCAT_GID=1000

  hermes:
    image: naphermes:latest
    container_name: hermes
    restart: unless-stopped
    command: ["gateway", "run"]
    volumes:
      - ./hermes-data:/opt/data
    environment:
      - HERMES_HOME=/opt/data
      - NAPCAT_URL=http://napcat:3000
      - NAPCAT_TOKEN=你的token
      - NAPCAT_WEBHOOK_HOST=0.0.0.0
      - NAPCAT_WEBHOOK_PORT=8880
      - NAPCAT_ALLOW_ALL_USERS=true
      - DEEPSEEK_API_KEY=sk-xxxx
    ports:
      - "8880:8880"
    depends_on:
      - napcat

networks:
  default:
    driver: bridge
```

## 构建与启动

```bash
docker compose build --no-cache
docker compose up -d
```

## NapCat 配置

在 NapCat Web UI（`http://localhost:6099/webui`）的 **OneBot11** 设置中：

1. **HTTP 服务**：host `0.0.0.0`，端口 `3000`，设 access token
2. **HTTP 上报**：URL `http://hermes:8880/napcat/webhook`
