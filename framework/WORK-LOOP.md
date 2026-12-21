# Work Loop — 通用 9 步 Ticket 處理流程

> 框架正典。佔位符由各 instance `CLAUDE.md` 指定：`{ticket_system}`、`{branch_pattern}`、`{memory_root}`。

## On-Demand Scan（按需盤點）
- 唯讀掃描 `{ticket_system}` 指派清單，依優先序與截止日產出摘要；**未動工前不建立 STM 檔案**。

## Step 1: Retrieve（檢索與選模）
1. **先同步現況**：對本 instance 與本票相關 repo 跑一次 `git fetch origin {branch}` 與 `git status -sb`；落後先 pull/rebase，同步後一律直接讀本地檔。
2. **讀 L2 索引與經驗**：讀 STM/LTM `_index.md`（含過期檢查，見 `RETRIEVAL.md`），Grep 相似 STM（重看 `## Failures`）與 LTM。
3. **稀疏教訓注入（1–2 條）**：用關鍵字 Grep `framework/ENGINEERING-LESSONS.md`，挑最相關的 1–2 條原文抄進 STM `## Ticket Analysis`，方案呈報時明說遵守方式。
4. **L4 驗證**：讀 `{ticket_system}` 最新狀態、留言與關聯單；子單／遷移單必先讀父單與已結姊妹單結論，排除已退役死碼，STM 不同步當場修正。
5. **Model Triage（必做）**：執行 `paf select-model --title "{ticket_title}" --body "{summary}" --author-family <claude|gemini>`（`MODEL-BENCHMARK.md`），決定 `tier`（`trivial/standard/complex/critical`）與 `planner`/`executor`/`reviewer` 模型及 effort，寫入 STM `### Model Plan`。

## Step 2: Analyze（分析與不變條件）
1. 依 `Model Plan` 派發唯讀 Explore 子代理掃描相關程式碼與設定（回傳結論非檔案傾倒；無相依子任務預設平行）。
2. 辨識影響範圍、相關服務與風險類型。
3. **寫下不變條件（`FIRST-PRINCIPLES.md`）**：列出輸出全部讀者（UI、PDF、email、帳務、下游服務）及各自讀取欄位；換流程／服務／API／route 必驗「同輸入新舊輸出逐欄一致」；修 bug 必寫被違反條件與既有檢查漏網原因。
4. 草擬 1–3 個方案並記錄至 STM `## Ticket Analysis` 與 `## Approaches Considered`。

## Step 3: Debate（正反辯論 — 按風險分級）
- **Routine**（照既有 pattern 的設定票）：跳過 debate，方案註明依循的既有 ticket。
- **Code change / 新 pattern / incident / 影響 prod 資料**：派發三個獨立輸入子代理（依 `Model Plan` 顯式傳 `--model` 與 `--effort`）：
  - **正方**（輸入：ticket + 推薦方案）：每項可行性主張必附自查 `file:line` 或資料證據。
  - **反方**（輸入：方案 + 相關碼，**不給主代理推論**）：質疑風險、邊界、更簡替代案與可測試性（seam 在哪、是否全 mock），並做至少一次真實反證（query／重現／反例 row）。
  - **裁判**（輸入：正反報告與證據）：逐條標記 `evidenced` 或 `inferred`（`inferred` 不計入結論，帶入 Step 4 待驗證），裁定採納／修改／退回。
- **Verdict ledger**：寫入 `{memory_root}/storage/debate_ledger.md`（`| 日期 | ticket | 結論 | evidenced/inferred | outcome |`，初值 `pending` 由 Step 8 回填）；累積 >= 3 筆已回填 outcome 前不放寬審查門檻。

## Step 4: Plan & Trust-Zone Gate（方案與 Test Plan）
將摘要、推薦方案、**Test Plan**（驗證方式、seam、僅能 mock 的邊界與原因）與待確認事項寫入 STM。**寫不出 Test Plan 不可進 Step 5**（屬設計缺 seam，回頭改方案）。
- **`zone: "autonomous"`**：需求明確且無花費／公開授權變更，寫完 Test Plan 直接進 Step 5。
- **`zone: "guarded"`**：涉及跨服務契約、DB schema 變更或需求歧義先問使用者；獨立修復可推進至預演，`main` 合併前必停。

## Step 5: Execute（先測後寫）
1. 建新 branch 或獨立 worktree：`git checkout -b {branch_pattern}`。
2. **先寫行為級測試骨架再寫實作**（arrange/assert 空殼）；骨架卡關代表缺 seam，回 Step 4 修設計。
3. 逐步實作並跑 `paf lint-code`（擋 CJK、浮動 `void` promise、硬編碼 URL fallback、憑證、註解膨脹）。
4. 遇錯立即把完整錯誤與假設寫進 STM `## Failures`，低風險修復續跑、高風險暫停回報；完成後更新 `## Code Changes`。

## Step 6: Deterministic Verify & Cross-Model Consensus
1. 跑 `paf verify --repo {repo} --mode pre-push` 產生 SHA-pinned 驗證產物（`dune_lint`、`rule_hygiene`、lint、typecheck、行為級 unit test、boot smoke）。
   - 驗證須對齊 Step 2 不變條件，在讀者層與對照組逐欄比對完整集合（只數列數不算驗證）；`paf factcheck` claims 納入這些不變條件。
   - 換流程／API／服務／route 必用同批真實輸入逐表逐欄 diff 新舊輸出，差異說明完畢才結票。
2. 執行 `paf ship --repo {repo} --consensus --author-family <claude|gemini>` 驅動持久化雙模型共識（`claude <-> gemini` 隔離 worktree、剝離密鑰與 `GH_TOKEN`、每輪由 `model_router.py` 選模、HMAC 簽章、`max_rounds` 預設 3；完整安全邊界見 `CONSENSUS-MERGE.md`）。

## Step 7: Auto-Merge, Teardown, Post-Deploy & Docs
1. 明確路徑暫存並 commit（禁 `git add -A`）：`git commit -m "[{ticket_id}] {summary}"`。
2. 依 `.agent-verify.json` `zone` 完成合併、關雙 session、跑 `post_merge_check` 與選配 `deploy` + `post_deploy_check`（規則見 `CONSENSUS-MERGE.md`）：
   - **`autonomous`**：共識 `approve` + CI 綠後自動原子合併；`human_only_files`（如 `CORE.md`）或 `governance_requires_human: true` 必停等 Leo。
   - **`guarded`**：僅 `staging_branches` 可自動合併；非預演分支停 `PAUSED_FOR_MAIN_APPROVAL` 並服從人類同事審查與工作區更嚴規則。
3. **文件同步**：檢查並更新受影響文件（含新 error code／status，改舊述明註先前行為，禁寫未部署能力；無對應文件直說無）。
4. 以 `profiles/engineering.md` 四段結案格式回報（問題／原因與位置／解法／為何有效）。

## Step 8: Retrospective（回顧與教訓回流）
依 `skills/work-loop/RETROSPECTIVE.md` 讀完整 STM 並寫回 `## Retrospective` 與 `## Lessons Learned`：
1. 比對初始假設 vs 最終結果與改動範圍。
2. 每個失敗寫三件事：被違反不變量、漏檢原因、補上機制，並依 `ENFORCEMENT-LADDER.md` 下推至最低可強制階（1–6 階帶機制走）。
3. 評信心度 1–5，並回填 `debate_ledger.md` outcome（`clean`/`rework`/`incident`/`abandoned`）。
4. **必做跨倉蒸餾檢查**：去公司與系統名後換環境仍成立的通則，立即透過 `paf propose-lesson` 提交（`runtime-rule` 進 `project-agent-factory`、`scaffold-pattern` 進 `personal-agent-factory`）；無則明說「本次無可蒸餾」。

## Step 9: Journal（只寫 Journal，不直寫 LTM）
依 `RETRIEVAL.md` 寫入結構化 `{memory_root}/journal/YYYY-MM-DD-{slug}.md`（<= 4 KB，符合 `journal_hygiene.py` schema 與去重規則），不直接改 `long-term-memory/`（由 `paf dream` 統一蒸餾）。

## 暫停規則
- **`autonomous`**：僅於需求矛盾、花費、私有轉公開／開源授權、`human_only_files` 或自動回滾失敗時暫停。
- **`guarded`**：非預演分支合併前、對外以人類名義發訊、DB 破壞性變更或需求不明時暫停。
