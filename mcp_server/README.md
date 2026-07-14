# MOLi Door MCP Server

讓 **ChatGPT**（透過 OpenAI Secure MCP Tunnel）或 Tailnet 內的 MCP client
直接操作 MOLi 門禁，免去進網頁後台。

本服務是一個**獨立程序**：透過 HTTP 呼叫既有後端的 `/admin/*` REST API，本身不碰 GPIO、不重寫門禁邏輯。所有動作仍會經過後端既有的 `DoorEvent` 稽核與 Telegram 通知，且因服務帳號命名為 `🤖 Hermes (MCP)`，通知會自動標示為 Hermes 所為。

> ⚠️ 為何獨立部署：`mcp` SDK 需要的 Starlette 版本與後端鎖定的 FastAPI 0.109 不相容，因此 MCP server 必須有**自己的相依套件與映像**（見 `requirements.txt` / `Dockerfile.mcp`）。

## 架構

```text
ChatGPT ──OpenAI Secure MCP Tunnel──▶ tunnel-client（Pi）
                                            │
                                            ▼
Tailnet MCP client ──Bearer────────▶ MOLi MCP Server ──短效 JWT──▶ MOLi 後端
                                    （Tailscale IP:8002）          （127.0.0.1:8000）
```

兩道驗證：
1. **client / tunnel-client → MCP**：靜態 `MCP_AUTH_TOKEN`（bearer），由 `BearerAuthMiddleware` 檢查。
2. **MCP → 後端**：服務帳號帳密換取短效 JWT（`POST /auth/token`），過期自動續期。

## 安全設計重點

- **只綁定 Tailscale 介面**：啟動時自動偵測 `tailscale0` 的 IP；偵測失敗會**拒絕啟動**（不退回 `0.0.0.0`）。可用 `MCP_HOST` 明確指定。
- **即時撤銷**：停用服務帳號（`scripts/create_mcp_service_account.py disable`）即讓所有既有 token 立刻失效。
- **每動作速率限制**：開門 2/分、模式 5/分、CRUD 10/分（可調），擋住失控/被劫持的 agent 灌爆實體門鎖。
- **最小權限**：刻意不提供管理員帳號 CRUD、批次刪除、`simulate-scan` 等工具。

## 設定步驟

### 1. 在後端建立服務帳號（在主程式環境執行）
```bash
python -m scripts.create_mcp_service_account create --username hermes
# 輸出的 secret 只顯示一次，請立即保存到 .env 的 MCP_BACKEND_PASSWORD
```

### 2. 產生 client → MCP 的 bearer token
```bash
python -c 'import secrets; print(secrets.token_urlsafe(48))'
# 填入 .env 的 MCP_AUTH_TOKEN
```

### 3. 填寫 `.env`（參考 `.env.example` 的「Hermes MCP Server」段）
```
MCP_AUTH_TOKEN=<上一步產生的 token>
MCP_BACKEND_USERNAME=hermes
MCP_BACKEND_PASSWORD=<服務帳號 secret>
MCP_PORT=8002
# MCP_HOST=100.x.y.z   # 自動偵測失敗時才需手動指定
```

### 4. 建置並部署（樹莓派 ARM64）
```bash
docker buildx build --platform linux/arm64 -f Dockerfile.mcp -t bs10081/moli-door-mcp:dev --push .
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose pull && docker compose up -d hermes-mcp"
```

### 5. 連接 client

- Tailnet 內的 client：指向 `http://<tailscale-ip>:8002/mcp`，並帶上
  `Authorization: Bearer <MCP_AUTH_TOKEN>`。
- ChatGPT：依根目錄 [`DEPLOY_MCP.md`](../DEPLOY_MCP.md) 的 Phase 3 安裝官方
  `tunnel-client`。Tunnel client 對本服務的 discovery 與一般 MCP request 都必須帶上
  同一個 bearer token。

## 本機開發

MCP server 需自己的 venv（與主程式相依不相容）：
```bash
python3 -m venv .venv-mcp
.venv-mcp/bin/pip install -r mcp_server/requirements.txt
# 後端先在另一個 terminal 以主程式 venv 跑起來（DEV_MODE=true）
MCP_AUTH_TOKEN=dev MCP_BACKEND_PASSWORD=<secret> MCP_HOST=127.0.0.1 \
  PYTHONPATH=. .venv-mcp/bin/python -m mcp_server.server
```

## 工具一覽（15 個）

| 工具 | 類型 | 後端端點 | 限流 |
|------|------|----------|------|
| `door_get_status` | read | `GET /admin/door/status` | — |
| `door_events` | read | `GET /admin/door/events` | — |
| `list_users` / `get_user_cards` | read | `GET /admin/users[/{id}/cards]` | — |
| `list_cards` | read | `GET /admin/cards` | — |
| `query_access_logs` / `get_stats` | read | `GET /admin/logs` · `GET /admin/stats` | — |
| `door_unlock` | write | `POST /admin/door/unlock` | 2/分 |
| `door_set_mode` | write | `PUT /admin/door/settings` | 5/分 |
| `create_user` / `update_user` / `delete_user` | write | `…/admin/users…` | 10/分 |
| `create_card` / `update_card` / `delete_card` | write | `…/admin/cards…` | 10/分 |

> `create_card` 為手動輸入 RFID UID；需實體刷卡綁定（90 秒雙刷流程）請仍用後台網頁。
