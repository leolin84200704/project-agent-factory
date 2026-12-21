# High-Trust Environment Repo — 結構準則、新建骨架與瘦身流程

> 適用建立全新產品倉庫，或改造既有倉庫達 High-Trust 標準。通用工程紀律見 `ENGINEERING-LESSONS.md`，效能優化見 `OPTIMIZATION.md`，強制階層見 `ENFORCEMENT-LADDER.md`。

## 信任區與所有權邊界
動手前先讀 `.agent-verify.json` 的 `zone`：
- **`zone: "autonomous"`（個人倉庫）**：新倉依流程 A 建置，既有倉依流程 B 瘦身改造並補齊閘門；含 `.agent-verify.json`、CI、hooks、skills 之變更皆由異質模型共識確認後自動合併、關 session 並跑 `post_merge_check`／`deploy`／`post_deploy_check`（`human_only_files` 除外，見 `CONSENSUS-MERGE.md`）。
- **`zone: "guarded"`（公司／團隊倉庫）**：僅唯讀盤點六項準則，將缺口寫進 instance `long-term-memory/guardrail-gaps.md` 交由使用者裁決；非 `staging_branches` 合併前停在 `PAUSED_FOR_MAIN_APPROVAL` 並服從人類同事審查。

## 一、六項 High-Trust 結構準則

### 1. 同功能單一目錄集中與一對一命名
- 同一功能的入口、控制器、領域邏輯、schema 與單元測試放同目錄，檔名與符號 1:1 對應。可部署服務之間禁止互相直匯原始碼，共用碼僅放明確邊界的共用套件。
- Agent 工具與技能倉庫：每個核心工具放 `tools/<name>/` 附機器驗證 `manifest.yaml`（必填 `name`/`description`/`version`/`owner`/`trigger`/`entrypoint`/`tests`/`inputs`/`outputs`/`used_by`/`reversibility`/`limitations`，`description <= 360` 字元）；技能放 `skills/<name>/SKILL.md`（同套 frontmatter，`description <= 1024` 字元）。由 `framework/checks/validate_manifests.py` 驗證並自動產生 `framework/_catalog.md`，禁止手寫。

### 2. 名稱如實反映底層技術的極薄共用層與範本
- 共用元件名稱直接反映底層實作（DB pool、TTL KV/list store、retry、通道 client），禁把關聯表包裝成快取／欄式引擎名，禁留純轉發單一 HTTP 呼叫的中介代理。
- 多服務倉保留一個通過全部靜態與啟動測試的標準範例目錄供複製。
- 每個 DB 連線池必掛閒置 `error` 監聽器並設明確 `max` 上限；冷啟動冪等 DDL 必以 advisory lock 序列化。

### 3. 機器雙向驗證的 `FEATURE_MAP.md`
- 根目錄維護 `FEATURE_MAP.md`，列出運作中服務／套件入口、HTTP 路由或排程觸發、Agent 工具與正式 SQL 資料表。
- 以確定性腳本 `scripts/check-architecture.*`（置於 `commands.lint`）做雙向 1:1 核對：新路由／新表未登記報錯，殘留已刪路徑／舊表也報錯。腳本須設最低匹配數下限（檔案數、路由數、表數）防空集合假綠燈，寫完須實際注入錯表名／假路由確認回傳非零後還原。

### 4. 分層硬性靜態與邊界欄杆（`ENFORCEMENT-LADDER` 1–6 階）
- 根目錄設 `.agent-verify.json`（啟用 `dune_lint`，固定 `commands` 鍵：`lint`/`typecheck`/`unit_test`/`boot_smoke`/`replay`/`post_merge_check`/`deploy`/`post_deploy_check`），`.github/workflows/ci.yml` 執行完全對齊的指令；僅倉庫內含 `bin/paf` 時遠端呼叫 `python3 bin/paf verify --repo . --mode ci`。
- `dune_lint.cjk_allow_globs` 僅精確列舉必要單檔，禁對整個目錄開萬用豁免。
- 記憶型／規則倉須在 `.agent-verify.json` 宣告 `bootstrap`（`files` + `ceiling_bytes`）並於 `commands.lint` 跑 `bootstrap_budget.py --repo .`，另可設 `rule_hygiene`（`max_total_md_bytes`、`forbidden_paths`、`file_limits`、`journal`）；超標先刪重複與敘事，調高上限為最後手段。
- 架構檢查同步掃 `src/` 與 `test/`，禁止跨服務直匯、退役套件、`--passWithNoTests` 與 `*-latest` 浮動模型別名。

### 5. 閉環執行與完整生命週期啟動測試
- 行為級單元測試覆蓋所有結構的 TTL 過期過濾、`LIKE` 萬用字元（`%`/`_`）跳脫、零與負數邊界、以及暫時性／5xx 重試對比 4xx 即時失敗；禁止全 mock 自證。
- 每個可部署服務具備放入 `commands.boot_smoke` 或 `commands.unit_test` 的啟動測試：在隔離測試 env 下跑完完整容器初始化（如 `await moduleRef.init()`）並讀取磁碟設定與靜態資產；NestJS 同步走 `framework/githooks/lib/nest-di-smoke.sh`。

### 6. 雙異質模型對抗審查與線上雙向驗收
1. 明確路徑提交後執行 `paf lint-code` 與 `paf verify --repo . --mode pre-push`，派唯讀盲審子代理對 diff 與輸出獨立審查並以 `paf record-review --verdict approve` 鎖定 `HEAD` SHA。
2. 執行 `paf ship --repo . --consensus --author-family <claude|gemini>` 驅動持久化雙模型共識，每抓到真實缺陷必補成永久測試或靜態規則。
3. 達成最新 SHA `approve` + CI 全綠後原子合併、關閉雙 session、執行 `post_merge_check`／`deploy`／`post_deploy_check`（詳 `CONSENSUS-MERGE.md`）。
4. 核對線上映像檔 SHA 與啟動日誌，於真實通道完成出站＋進站雙向驗收後才刪退役雲端資源，並跑 `paf garden --repo . --prune-merged-branches`。

## 二、流程 A — 新建個人 High-Trust Repo
1. **目錄骨架**：單服務用 `src/` + `test/`；多服務用 `apps/`（或 `services/`）+ `packages/shared/`，同功能共置。
2. **共用層與範本**：建如實命名的薄原語（pool `error` listener + `max`、advisory-locked DDL）與最小標準範本。
3. **文件與雙向檢查**：建 `README.md`、`FEATURE_MAP.md` 與 `scripts/check-architecture.*`（含下限與禁令），注入反例驗證失敗後還原。
4. **驗證契約與 CI**：建 `.agent-verify.json`（`zone: "autonomous"`、`require_blind_review: true`、`consensus.require_hmac: true`、`dune_lint.enabled: true`）與對齊的 `.github/workflows/ci.yml`。
5. **行為與啟動測試**：補齊 TTL／跳脫／邊界／重試單測與每服務完整 `init()` boot smoke。
6. **首筆 PR 交付**：依準則 6 走完 `paf verify` -> 盲審 -> `paf ship --consensus` 自動合併與合後驗收。

## 三、流程 B — 既有 Repo 診斷與瘦身改造
- **階段 0 — 同步與流量基準**：`git fetch` 同步並記錄檔數／LOC／測試基線；查過去 30–90 天生產流量前，先以同語法查已知活躍服務作對照組，對照組有效才認定目標為零流量。
- **階段 1 — 盤點缺口**：對照六項準則列出零流量服務、純轉發代理、死碼、誤導性包裝、過期文件與缺失閘門；`guarded` 倉寫入 `guardrail-gaps.md` 後停止，`autonomous` 倉開分支續做。
- **階段 2 — 統一薄共用層**：收斂每服務單一 DB pool（含 `error` listener 與 `max`）、統一 TTL／跳脫／負數邊界原語與 advisory-locked DDL。
- **階段 3 — 刪除閒置資產**：刪除對照組證實零流量的服務、死碼、冗餘設定與過期文件，收斂成單一真實 `README.md` 與 `FEATURE_MAP.md`，核對活躍路由與資料表零退化。
- **階段 4 — 補齊閘門與啟動測試**：實作雙向 `scripts/check-architecture.*`（附反例驗證）、對齊 `.agent-verify.json` 與 `ci.yml`、收緊 `cjk_allow_globs`、補齊每服務完整 `init()` boot smoke 至 `paf verify` 全綠。
- **階段 5 — 提交與雙模型共識**：明確路徑 commit -> `paf verify` -> 盲審 `paf record-review` -> `paf ship --consensus`，每個 review 缺陷轉永久測試，共識 + CI 綠後自動合併與部署再測。
- **階段 6 — 線上驗收與清理**：核對線上映像 SHA 與啟動日誌，實測真實通道出站＋進站雙向 round-trip，再刪退役雲端資源並清理已合併分支。

## 四、驗收檢查表
- [ ] 同功能檔案與測試共置單一目錄，服務間零跨目錄直匯
- [ ] 薄共用層名稱如實、無純轉發代理、具標準範本；DB pool 有 `error` listener + `max`、冷啟動 DDL 有 advisory lock
- [ ] `FEATURE_MAP.md` 由 `commands.lint` 的 `scripts/check-architecture.*` 雙向驗證且具匹配下限與反例測試
- [ ] 架構檢查涵蓋 `src/` 與 `test/`，攔截退役套件、`--passWithNoTests`、`*-latest`
- [ ] `.agent-verify.json` 與 `ci.yml` 對齊、`dune_lint` 開啟、`cjk_allow_globs` 精確到單檔；記憶倉具 `bootstrap_budget.py`
- [ ] 單元測試覆蓋 TTL／跳脫／零負數邊界／重試分流；每服務具隔離 env 的完整 `init()` 啟動測試
- [ ] 走完 `paf verify`、盲審 `paf record-review`、`paf ship --consensus`、映像 SHA 核對與真實通道雙向驗收
