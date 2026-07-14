# 部署 Runbook：Hermes MCP（兩階段、可控時序）

目標：把「Hermes MCP」功能上線到生產樹莓派,**全程不讓開門功能中斷**,且**由你決定後端更新的時間點**(不被 Watchtower 在你還沒準備好時自動更新)。

## 心智模型(先讀這段)

| 元件 | 誰負責更新 | 是否影響開門 |
|------|-----------|------------|
| 後端 `moli-door`(`:dev`) | Watchtower 監看 `:dev` 標籤,有新 digest 就自動更新 | 是 → 本次改動向後相容,更新後仍照常開門 |
| MCP `hermes-mcp`(`:dev`) | **Watchtower 不碰**(`watchtower.enable=false`) | 否 → 獨立容器,壞了也不影響門禁 |

**控制時序的關鍵:Watchtower 只會自動更新「正在跑的容器所用的那個標籤」(`:dev`)。只要你還沒把新後端推上 `:dev`,Watchtower 就完全不會動後端。** 所以我們用一個**獨立 staging 標籤**先把新後端做好、驗證,等你決定好時間,再推上 `:dev` 並手動立即部署。

> 重要前提:**新後端不需要改 `.env`**(唯一新增的 `SERVICE_TOKEN_EXPIRE_MINUTES` 有預設值,後端也完全不讀 `MCP_*` 變數)。`.env` 只在 **Phase 2 上 MCP 容器時**才要加東西。

---

## Phase 0 — 準備(不影響生產)

1. **整理並提交程式碼。** 目前工作目錄同時有 liquid-glass 前端改動 + 本次 MCP 後端改動;build image 會把工作目錄的內容全部打包進去。請先決定要進 image 的範圍並提交(建議獨立分支,例如 `feat/hermes-mcp`),讓 image 從一個明確的 commit 建出。

2. **確認 Pi 上的 repo checkout 會更新到含新 `docker-compose.yml` 的版本**(Phase 2 需要)。Pi 通常透過 `git pull` 取得;先別 pull,等到 Phase 2 再做。

3. **備份生產 DB(保險)。** 新後端啟動時會自動對 `admins` 表加兩個欄位(`account_type`/`is_enabled`,SQLite 安全的帶預設 `ALTER`,既有管理員自動為 `human`/`enabled`,登入不受影響)。仍建議先備份:
   ```bash
   ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && cp data/moli_door.db data/moli_door.db.bak-$(date +%F)"
   ```

4. **保留可回滾的後端 image(保險)。** 在 Pi 上把目前正在跑的後端 image 打一個本地 rollback 標籤,之後若需回滾可立即用:
   ```bash
   ssh moli-door "docker tag bs10081/moli-door:dev bs10081/moli-door:rollback"
   ```

---

## Phase 1 — 上線新後端(你決定時間點)

### 1-1. 用 staging 標籤建置、推送(此時 Watchtower 不會動,生產照舊跑舊版)
在開發機(本機)執行:
```bash
docker buildx build --platform linux/arm64 \
  -t bs10081/moli-door:mcp-rc --push .
```
> 推到 `:mcp-rc` 而非 `:dev`。Watchtower 監看的是 `:dev`,所以它**完全不會**因此更新生產。生產仍跑舊 `:dev`,開門照常。

### 1-2. 選定維護時間,正式切換到 `:dev`
到你選好的時間點,把同一份 image 推上 `:dev`,並在 Pi 上**手動立即部署**(不等 Watchtower 的 5 分鐘輪詢):
```bash
# 開發機:把驗證過的版本推上 :dev
docker buildx build --platform linux/arm64 -t bs10081/moli-door:dev --push .

# Pi:立即拉取並重啟「只有」後端
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose pull moli-door && docker compose up -d moli-door"
```
> 之後 Watchtower 在下次輪詢時看到本地已是最新 `:dev` digest → 不做任何事(no-op)。不會有重複部署。

**(可選)更保險:切換期間暫停 Watchtower**,避免任何競態:
```bash
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose stop watchtower"
# …完成 1-2 並驗證後…
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose up -d watchtower"
```

### 1-3. 驗證後端(門禁照常 + 新端點就緒)
```bash
# 開門功能:用後台網頁登入、按遠端開門,或實體刷卡一次,確認門會開。
# Bearer 端點就緒(用任一現有管理員帳密換 token 應得 200):
ssh moli-door "curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  http://127.0.0.1:8000/auth/token -d 'username=<admin>&password=<pw>'"
# 期望:200
```
若開門異常,見最下方「回滾」。**確認門禁正常後,才進 Phase 2。**

---

## Phase 2 — 上線 MCP 容器(Watchtower 不會碰它)

### 2-1. 建置並推送 MCP image(獨立映像)
```bash
docker buildx build --platform linux/arm64 \
  -f Dockerfile.mcp -t bs10081/moli-door-mcp:dev --push .
```

### 2-2. 在後端建立 Hermes 服務帳號(在 Pi 上、用後端容器執行)
```bash
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && \
  docker compose exec moli-door python -m scripts.create_mcp_service_account create --username hermes"
# 輸出的 secret 只顯示一次 → 複製下來,等下填進 .env 的 MCP_BACKEND_PASSWORD
```

### 2-3. 產生 Hermes → MCP 的 bearer token
```bash
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

### 2-4. 更新 Pi 上的 repo 與 `.env`
```bash
# 取得含新 docker-compose.yml(hermes-mcp 服務)的程式碼
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && git pull"
```
在 Pi 的 `.env` 末端加入(參考 `.env.example` 的「Hermes MCP Server」段):
```
MCP_AUTH_TOKEN=<2-3 產生的 token>
MCP_BACKEND_USERNAME=hermes
MCP_BACKEND_PASSWORD=<2-2 的 secret>
MCP_PORT=8002
# 若自動偵測 tailscale0 失敗,再手動指定:MCP_HOST=100.x.y.z
MCP_DOCKER_IMAGE=bs10081/moli-door-mcp:dev
```

### 2-5. 啟動 MCP 容器(只動 hermes-mcp,不重啟門禁)
```bash
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose pull hermes-mcp && docker compose up -d hermes-mcp"
```

### 2-6. 驗證 MCP
```bash
# 確認綁定在 Tailscale IP(不應出現 0.0.0.0:8002)
ssh moli-door "ss -tlnp | grep 8002 || echo '檢查日誌'"
ssh moli-door "docker logs hermes-mcp-server --tail 20"

# 從 Hermes 那台(同 Tailscale 網段)打 health(免授權)
curl -s http://<tailscale-ip>:8002/health     # 期望 {"status":"ok",...}
# 帶錯 token 應 401,帶對 token 才放行
```

### 2-7. Tailnet 內直接連線（選用）
Tailnet 內的 MCP client 可指向 `http://<tailscale-ip>:8002/mcp`，標頭帶
`Authorization: Bearer <MCP_AUTH_TOKEN>`。

## Phase 3 — 透過 OpenAI Secure MCP Tunnel 連接 ChatGPT

`100.x` Tailscale 位址不在公網，ChatGPT 雲端無法直接存取。官方做法是在 Pi 上執行
[`openai/tunnel-client`](https://github.com/openai/tunnel-client)，由 Pi 主動以 HTTPS
連到 OpenAI，門禁 MCP 仍只留在私有網路。

1. 在 [OpenAI Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels)
   建立 tunnel，取得 `tunnel_id` 與 runtime API key。Platform organization 必須和要使用的
   ChatGPT workspace 關聯。
2. 在 Pi 安裝最新版 ARM64 `tunnel-client`，不要在文件中寫死舊版下載 URL。
3. 初始化 HTTP MCP profile：
   ```bash
   export CONTROL_PLANE_API_KEY='sk-...'
   export MCP_AUTH_TOKEN='<與 .env 相同的 MCP_AUTH_TOKEN>'
   tunnel-client init \
     --profile moli-door \
     --tunnel-id tunnel_... \
     --mcp-server-url http://100.72.74.25:8002/mcp \
     --mcp.extra-headers 'Authorization: env:MCP_AUTH_TOKEN' \
     --mcp.discovery-extra-headers 'Authorization: env:MCP_AUTH_TOKEN'
   tunnel-client doctor --profile moli-door --explain
   tunnel-client run --profile moli-door
   ```
4. Production 應改由 systemd 管理，runtime API key 與 MCP token 放在權限 `0600` 的
   EnvironmentFile；服務需在 `tailscaled`、`docker` 與 `hermes-mcp` 就緒後啟動。
5. 在 ChatGPT 開啟 developer mode，進入 Settings → Plugins，新增 app，Connection 選
   **Tunnel** 並選擇對應的 `tunnel_id`。掃描完成後確認 15 個工具都有安全標記；寫入與
   刪除操作應觸發 ChatGPT 確認。

驗證順序：`hermes-mcp` health → `tunnel-client doctor` → tunnel admin UI `/ui` ready →
ChatGPT 列出工具 → 呼叫唯讀 `door_get_status`。最後才以人工在門旁確認一次
`door_unlock`，避免在無人監看時測試實體門鎖。

---

## 回滾

- **後端**:重新部署保留的 rollback image,門禁立即回到舊版:
  ```bash
  ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && \
    DOCKER_IMAGE=bs10081/moli-door:rollback docker compose up -d moli-door"
  ```
  (如需要,DB 也可還原 `data/moli_door.db.bak-*`;但新欄位是向後相容的,通常不必還原。)
- **MCP**:直接停掉,完全不影響門禁:
  ```bash
  ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose stop hermes-mcp"
  ```
- **緊急停用 Hermes 權限(不重新部署)**:停用服務帳號,既有 token 立即失效:
  ```bash
  ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && \
    docker compose exec moli-door python -m scripts.create_mcp_service_account disable --username hermes"
  ```

---

## Watchtower 行為速查
- 監看範圍:`--label-enable --scope moli-door` → 只更新有 `watchtower.enable=true` 且 scope=`moli-door` 的容器(目前只有 `moli-door`)。
- `hermes-mcp` 設了 `enable=false` → **永遠不會被自動更新**(更新節奏由你手動掌控)。
- 只要不推 `:dev`,後端就不會被自動更新 → 這就是 Phase 1 用 `:mcp-rc` staging 的用意。
