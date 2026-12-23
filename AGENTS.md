# Repository Guidelines

MOLi-stalknlock — RFID 門禁系統（FastAPI + SQLAlchemy/SQLite 後端、React 19 SPA 管理後台、獨立 Hermes MCP server），部署於 Raspberry Pi 作為 `linux/arm64` Docker image。

## Project Overview

- 功能：RFID 刷卡開門、一人多卡、門禁模式與每週排程、Telegram 通知、JWT 認證與速率限制。
- 三個獨立 deliverable：`app/`（門禁後端, port 8000）、`frontend/`（SPA, 被後端 served 而非独立 host）、`mcp_server/`（FastMCP Streamable HTTP, port 8002, 只 proxy 後端 REST）。
- 兩 Docker image：`bs10081/moli-door`（`Dockerfile`）與 `bs10081/moli-door-mcp`（`Dockerfile.mcp`）；依賴兩 set 不相相容，NEVER 合併。
- 發版機制：`VERSION` 文件是 single source of truth；`scripts/check_version.py` 拒絕 mismatch。

## Architecture & Data Flow

硬體 → 決策 → 副作用，全部在 `app/`：

1. `app/services/rfid_reader.py`（evdev scan loop, `SCANCODE_MAP` → digits）→ callback `app/main.py:handle_rfid_scan`。
2. `handle_rfid_scan` 檢查 active `RegistrationSession`（`app/services/registration.py`）→ 分支 `handle_register_mode`（二次刷卡綁定）或 `handle_normal_mode`（正常通行）。
3. 決策純 function：`app/services/door_mode.py` — `resolve_effective_access_mode`（default mode + `weekday_mode_overrides`）與 `evaluate_schedule`（`SCHEDULE_PHASE_*`）→ `get_card_access_decision`（`ACCESS_DECISION_*`）。
4. 副作用：`app/services/gpio_control.py`（relay: `open_lock`/`hold_unlock`/`force_lock`）+ `app/services/telegram.py` + 記錄 `access_logs`/`door_events`；`access_logs.direction` 由 `access_tracking.decide_direction`（同使用者方向交替假設）推斷，旗標 `direction_flags`＝`escort_suspected`（他人連刷）/`state_conflict`（交替矛盾或占用數 0 時離開）。鏡頭以 `PUT /api/door/unlocks/{id}/direction` 確認方向後，`direction_source`＝`camera`，並由 `access_tracking.apply_camera_direction` 重算同一人之後的推斷；`direction=auto` 取消確認。
5. 持續狀態：`app/main.py:lifespan` 啟動 `door_mode_heartbeat()`（15s loop）與 RFID loop；heartbeat 每輪呼叫 `sync_door_hardware_state` 對 persisted `DoorControlSettings` 強制每日 auto-lock / first-scan hold。

Auth 是 one gate, two credential sources:

- `app/routers/dependencies.py:get_current_admin` — `Authorization: Bearer <jwt>` 優先, `admin_token` Cookie 後備；每 `/admin/*` route 必須 declare `Depends(get_current_admin)`,未登入 → 401。
- Browser path: SPA 靠 Cookie（`frontend/src/services/api.ts` `withCredentials: true`）;程式 path: `POST /auth/token` 以服務帳號帳密換 JWT（`app/services/admin_management.py` 的 `account_type='service'` 帳號, `SERVICE_TOKEN_EXPIRE_MINUTES=60`)。
- `account_type='service_monitor'` 帳號只能呼叫 `GET /api/door/recent-unlocks` 與 `PUT /api/door/unlocks/{id}/direction`，`'service_monitor_open'` 另可呼叫 `POST /api/door/unlock`；`get_current_admin` 對 `ADMIN_ACCOUNT_TYPES` 以外的類型回 403。要開放端點給受限帳號，用 `require_account_types(...)` 建立專用 dependency。
- `mcp_server/backend.py:BackendClient` 只 centralises auth: lazy token fetch → cache → `Bearer` header → 401 時 refresh 一次並 retry once;tool functions 從未 see token。

SPA 是 client-side routed, not server-rendered:

- `frontend/src/App.tsx` react-router-dom tree;`basename` = `import.meta.env.DEV ? '/' : '/admin'`。
- `components/auth/ProtectedRoute.tsx` gates `/dashboard/*` via `authService.checkAuth()`;未 authenticated → `Navigate to="/login"`。
- Pages → `src/services/*Service.ts` → `src/services/api.ts`（axios, 401 interceptor → `/admin/login`）→ 後端 `/admin/*`。
- 後端 serves the built bundle: `app/main.py:serve_spa` returns `frontend/dist/index.html` for every `/admin/{path}`;`/assets` mount 為 SPA static;legacy `/dashboard/*` 307 → `/admin/dashboard/*`。
- 路由 registration order matters: `admin.router`（prefix `/admin`）is included BEFORE the `/admin/{full_path:path}` catch-all — new admin API endpoints MUST go into `app/routers/admin.py`, otherwise the catch-all swallows them and returns HTML.

## Key Directories

| Path | Purpose |
|------|---------|
| `app/main.py` | entrypoint: lifespan、heartbeat、RFID handler、mode-switch endpoint、SPA serving |
| `app/routers/` | `web.py`（`/`、`/login`、`/auth/token`、`/register`、`/check_status/*`）、`admin.py`（`/admin/*` CRUD + door control）、`api.py`（`/api/*`, DEV_MODE-only scan）、`dependencies.py`（auth gate） |
| `app/services/` | `door_mode.py`（mode/schedule state machine）、`registration.py`（binding session）、`access_tracking.py`（單讀卡機進出方向交替推斷＋代開/狀態衝突旗標，純函數）、`gpio_control.py`、`rfid_reader.py`、`auth.py`（JWT+bcrypt）、`admin_management.py`（service accounts）、`card_uid.py`（iOS NFC → RFID UID normalize）、`telegram.py` |
| `app/database.py` | SQLAlchemy models + `init_db()` + `_ensure_runtime_columns()`（SQLite-safe 欄位 additions） |
| `app/config.py` | 所有 env 變讀 at import + fail-fast validation（single place to add a setting） |
| `app/versioning.py` | runtime version source：`VERSION` file（`APP_VERSION` env 覆寫）→ `GET /api/version` build metadata |
| `app/timezone.py` | naive-UTC storage ↔ `Asia/Taipei` display helpers |
| `frontend/src/` | `App.tsx` routing、`pages/dashboard/*`、`services/*Service.ts`、`components/{ui,layout,auth,meta}/*`、`types/index.ts`、`lib/utils.ts`（`cn()`）、`config/navigation.ts` |
| `mcp_server/` | `server.py`（15 FastMCP tools + Bearer middleware）、`backend.py`、`config.py`、`rate_limiter.py` |
| `tests/` | stdlib `unittest`, mirrors module names |
| `scripts/` | `check_version.py`（CI version gate）、`create_mcp_service_account.py`（service-account CLI） |
| `templates/` `static/` | Jinja2 fallback login page + CSS（only used when `frontend/dist` missing） |
| `.github/workflows/docker-image.yml` | CI: version check → backend tests → frontend build → arm64 build+push |
| `DEPLOY_MCP.md` | two-phase production rollout runbook（staging tag → `:dev`, Watchtower timing） |

## Development Commands

```bash
# Backend (macOS: no evdev/RPi.GPIO → DEV_MODE=true)
.venv-backend/bin/python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Frontend dev server (Vite proxies /login,/logout,/admin,/register,/check_status,/mode,/me → :8000)
npm --prefix frontend run dev -- --host 0.0.0.0 --port 5173

# Tests (full suite needs requirements-dev.txt)
.venv-backend/bin/python -m unittest discover -s tests
python -m unittest tests/test_card_uid.py          # CI-gated subset, stdlib-only

# Frontend gates
npm --prefix frontend run build                    # tsc -b && vite build
npm --prefix frontend run lint                     # eslint flat config

# Version gate (run before any release build)
python scripts/check_version.py [--tag v<version>]

# Release build (ARM64; VERSION/GIT_SHA/BUILD_TIME must be passed)
docker buildx build --platform linux/arm64 \
  --build-arg APP_VERSION="$(cat VERSION)" --build-arg GIT_SHA="$(git rev-parse HEAD)" \
  --build-arg BUILD_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  -t bs10081/moli-door:dev -t bs10081/moli-door:latest --push .

# MCP image (separate deps)
docker buildx build --platform linux/arm64 -f Dockerfile.mcp -t bs10081/moli-door-mcp:dev --push .

# Raspberry Pi deploy (ssh alias `moli-door`)
ssh moli-door "cd /home/pi/Host/MOLi-stalknlock && docker compose pull && docker compose up -d"
```

## Code Conventions & Common Patterns

- Python: `snake_case` modules, `UPPER_CASE` module-level string constants as the enum system (`MODE_NORMAL = "normal"`, `SCHEDULE_PHASE_*`, `ACCESS_DECISION_*`) — no `enum`; mirror the same literals in `frontend/src/types/index.ts` (`DoorAccessMode`, `DoorSchedulePhase`). Newer modules use `from __future__ import annotations` + `str | None`; older use `Optional[...]` — match the file you edit.
- Router shape: `router = APIRouter(prefix="/admin", tags=["admin"])`; handler declares `db: Session = Depends(get_db)` and `current_admin: dict = Depends(get_current_admin)`; raise `HTTPException(code, "中文 detail")`; return plain dicts whose `message` is Chinese text the SPA renders verbatim.
- Testability convention: services accept `now: Optional[datetime] = None` and default to `app.timezone.utcnow()`; tests inject `now` or `unittest.mock.patch` instead of freezing time.
- Time invariant: SQLite stores **naive UTC** (`utcnow()`); aware UTC for in-memory (`utcnow_aware()`); display via `to_app_timezone`/`serialize_datetime`; convert local inputs via `app_time_to_utc_naive`. NEVER `datetime.utcnow()`.
- Error typing: domain exceptions carry meaning (`CardUIDNormalizationError(ValueError)`, `BackendError`); MCP tools never raise — `_safe()` converts failure to an error dict.
- MCP tool shape: `@mcp.tool(annotations=READ_ONLY|WRITE|DESTRUCTIVE)`; the Chinese docstring is model-facing (states rate-limit and read-only effects); state-changing tools check `_rate_limited(action, limit)` first; `door_set_mode` re-GETs status and returns `verified` + `verification_checks` — never claim unverified success.
- Frontend: `export const xxxService = { fn: async (...) => api.post(...) }` plain object (not class); pages `export const XxxPage: React.FC`; helpers are module-level `const` arrow fns above the page component. Import via `@/` alias (both `vite.config.ts` alias and `tsconfig.app.json` `paths`), e.g. `import { Card } from '@/components/ui/card'`.
- Shared API shapes live in `frontend/src/types/index.ts`; UI primitives in `frontend/src/components/ui/*` are hand-rolled on **`@base-ui/react`** (NOT Radix/shadcn CLI: primitives wrap `@base-ui/react/*` via `useRender`/`mergeProps`, variants via `cva`, classes via `cn()` from `src/lib/utils.ts`); sidebar nav is data in `src/config/navigation.ts` (`NavItem.id`/`href` must match `App.tsx` route paths).
- TS style: no semicolons, single quotes, `verbatimModuleSyntax` (`import x from`), strict + `noUnusedLocals`.
- Version sync: `VERSION` == `frontend/package.json` `version`; git tag must be `v<version>`. Bump all three in one commit.
- DB evolution: add columns through `app/database.py:_ensure_runtime_columns()` (idempotent `ALTER` with default) so existing SQLite files keep working; do NOT hand-edit `data/moli_door.db`.
- Root-level `*.py` are historical, not imported by `app/`: `door_system.py` (Flask-era), `check_db.py` (psycopg2), `migrate_*.py`, `create_*.py`, `register_user.py`, `view_sqlite.py`, and the whole `mm/` directory (legacy standalone prototype) — hardcoded paths (`/home/pi/Host/molidorbackend/...`). Same for the stray `app/main_fix.py` (inside `app/` but never imported by anything). NEVER extend or infer current behavior from them.
- DB file path gotcha: `DATABASE_URL` default is `sqlite:///./moli_door.db` (cwd-relative), so running the backend from the repo root silently uses the stray root `moli_door.db`; production `.env.example` uses `sqlite:///./data/moli_door.db` (compose mounts `./data`). All `*.db` are gitignored — check which file you're actually touching before inspecting data.
- `AGENTS.md` is the only maintained instruction source; `CLAUDE.md` is a pointer to it — never duplicate guidance there, edit `AGENTS.md` only.

## Important Files

- Entry points: `app/main.py`（`app = FastAPI(...)`, `lifespan`, `handle_rfid_scan`）, `mcp_server/server.py`（`python -m mcp_server.server`）, `frontend/src/App.tsx`.
- Config: `.env.example`（full variable inventory — copy to `.env`; `.env` is gitignored）, `app/config.py`, `mcp_server/config.py`, `docker-compose.yml`（`cap_add: SYS_RAWIO` + `systempaths=unconfined` + `network_mode: host`; `hermes-mcp` is `watchtower.enable=false`）, `VERSION`.
- Contract surfaces: `app/routers/admin.py` ↔ `frontend/src/services/adminService.ts` ↔ `mcp_server/server.py` — three views of the same endpoints; change all three together.
- Docs: `README.md`（user-facing setup）, `DEPLOY_MCP.md`（production rollout + rollback runbook）.

## Runtime/Tooling Preferences

- Python 3.11 is the target (`python:3.11-slim`, CI `3.11`); `requirements.txt` pins `fastapi==0.109.0`, `sqlalchemy==2.0.25`. `requirements-dev.txt` is the hardware-free macOS/Windows set (`sqlalchemy==2.0.45`, no `evdev`/`RPi.GPIO`) — use it for local dev and tests, with `DEV_MODE=true`.
- Three separate dependency sets, never merged: `requirements.txt`（backend image）, `requirements-dev.txt`（local）, `mcp_server/requirements.txt`（`mcp>=1.12.4` + `httpx` + `uvicorn>=0.30` — the `mcp` SDK needs newer Starlette than pinned FastAPI allows).
- Local interpreter: `.venv-backend/` (git-untracked; `.venv-mcp` reserved for the MCP SDK). Hardware guards are import-conditional (`EVDEV_AVAILABLE`, `GPIO_AVAILABLE` + `MockGPIO`) so the app imports cleanly on macOS.
- Frontend: Node 20 + npm + Vite 7 + `react-router-dom` 7 + Tailwind v4; no Bun, no pnpm. `npm ci` before `npm run build`.
- Configuration is env-only (12-factor): `app/config.py` calls `load_dotenv()` at import, `mcp_server/config.py` reads `os.getenv` at import — no CLI flags for the app; new settings go through those two modules.
- MCP refuses to bind `0.0.0.0` (`resolve_bind_host()` raises); it binds the detected `tailscale0` IP or explicit `MCP_HOST`.

## Testing & QA

- Framework: stdlib `unittest` only (no pytest, no frontend test framework). Files mirror modules: `tests/test_<module>.py`, run with `python -m unittest tests/test_x.py` or `discover -s tests`.
- Verified local result: `.venv-backend/bin/python -m unittest discover -s tests` → 55 tests, 6 skipped (`test_mcp_tool_metadata` self-skips via `skipIf(mcp is None)` because the MCP SDK lives in the other env). Bare `python3` fails 4 modules on missing `httpx`/`uvicorn` — install `requirements-dev.txt` first.
- Test isolation gotcha: `app.database` binds `engine`/`SessionLocal` at first import from `DATABASE_URL`; a test module needing an isolated DB must rebind `database.engine`, `database.SessionLocal` AND `dependencies.SessionLocal` (by-value import) — do not rely on test-file ordering. See `tests/test_bearer_auth.py`; test modules that import app code first must also set `DEV_MODE`/`JWT_SECRET_KEY` env before the import (`config.py` validates at import).
- CI gate is narrow: only `tests/test_card_uid.py` + `npm run build`; the rest is not CI-enforced, so a regression in `door_mode.py`/`admin.py` ships silently.
- Contract-test style to follow: assert exact normalized values (`convert_ios_serial_to_rfid_uid("F2:F1:51:14") == "0340914674"`), raised exception types, MCP `ToolAnnotations` hints, and HTTP behavior via `httpx.MockTransport` (`tests/test_mcp_backend.py`).
- Manual smoke for runtime surfaces (no harness exists): `POST /api/dev/simulate-scan` or `/admin/door/simulate-scan` (DEV_MODE only), `GET /admin/door/status`, `/admin/door` page rendering, `GET /api/version` for build metadata.
- MCP verification order (from `DEPLOY_MCP.md`): `hermes-mcp` `/health` → `tunnel-client doctor` → tunnel `/ui` ready → ChatGPT tool list → read-only `door_get_status` → only then a human-triggered `door_unlock`.
