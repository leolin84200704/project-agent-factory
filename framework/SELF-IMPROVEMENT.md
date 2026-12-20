# 自我提升系統 — dream、蒸餾、瘦身與兩個工廠的分工

> 這份文件回答三件事。每個 agent 每天晚上在做什麼；一條教訓怎麼從一次 session 走到正典規則；
> `project-agent-factory` 和 `personal-agent-factory` 為什麼是兩個 repo、各自負責什麼。
> 要改 dream 流程本身，讀 `framework/scripts/dream.md`；要改教訓怎麼回流，讀兩個 repo 各自的
> `CONTRIBUTING.md`。這份只講整體怎麼運作、以及為什麼這樣設計。

## 一、一句話的全貌

每個 agent 白天工作、晚上整理自己的記憶；整理的時候如果發現一條換個環境仍然成立的教訓，
就把它送回工廠；工廠每週把累積的教訓併進正典規則；另外有一個每週的體檢報告，只量不改，
負責發現前面任何一環安靜地停掉。

```
白天   agent 工作 ──→ 寫 journal（L3a）、更新 STM（L3b）
                          │
夜間   dream ────────────┤ 把 journal 蒸餾進 LTM、合併重複、重算分數、封存、遺忘
                          │
                          └─→ 可泛化的教訓 ──→ 工廠（兩條 lane，見第二節）
                                                   │
週日   整併器 ─────────────────────────────────────┘ 一次看完所有待處理教訓，指派編號，
                                                     開一個 PR 走雙模型共識自動合併
週日   體檢報告 ──→ 量測前面每一環有沒有安靜停掉（只量不改）
```

## 二、兩個工廠的差異

兩個 repo 的邊界（2026-12-19 定版）按**管理既有全部 Agent 的執行期與瘦身系統**對**從零創建新 Agent 的骨架模板**切分：

| | `project-agent-factory`（寫作 `$FACTORY`） | `personal-agent-factory` |
|---|---|---|
| 核心職責 | 管理既有全部 Agent 的**瘦身、開機與管理規則、self-improve 系統與執行期工具** | 專責**創建新 Agent 的骨架模板**與新建時參考的設計型錄 |
| 正典檔案 | `CORE.md`（L0，僅限 Leo 修改）、`profiles/personal.md`、`profiles/engineering.md`、`framework/ENGINEERING-LESSONS.md`、`bin/paf`、`framework/harness/`、`framework/hooks/`、`framework/scripts/` | `templates/code-agent/`、`templates/memory-agent/`、`templates/service-agent/`、`.claude/agents/meta-agent.md`、`PATTERNS.md`、`MANIFEST.md`、`lessons-inbox/`、週整併器 |
| 誰在用 | 每一個既有 Agent，每天開機與夜間排程直接執行 | 只有要從零長出新 Agent、或定期核對設計模式版本時 |
| 載入時機 | L0 內嵌全域；L1 依 `instance.json` `profile` 二選一載入 `profiles/personal.md` 或 `profiles/engineering.md`；`framework/` 按需 | 平常開對話完全不載入，零開機 token 成本 |

拿一條規則或資產來分：

- 只要改了之後，既有 Agent 下次開機、寫程式、攔截錯誤或半夜整理記憶就會**直接用到**，全部歸 `project-agent-factory`。
- 只要是**新建 Agent 用的空白專案骨架**或給新專案／獨立機器人服務抄的設計模式，平常開對話不載入，全部歸 `personal-agent-factory`。

### 為什麼兩邊的回流流程不一樣

這一點很重要，而且是 2026-12-13 才用痛苦的方式學到的。

`ENGINEERING-LESSONS.md` 是**不編號**的 bullet 列表。十個 instance 同時各開一個 PR 往裡面加一條，
git 各自合併乾淨，互不干擾。這條 lane 已經合併 78 個 lesson PR，open 0 個。

`PATTERNS.md` 是**有編號**的型錄。編號被 instance manifest 的 `patternsInherited[]`、
被其他 pattern 的交叉引用、被 PR 歷史引用，而且 CI 斷言編號必須連續。
每個 instance 各自猜下一個空編號的結果是六個分支都宣告 `## 28.`、四個都宣告 `## 31.`，
**合併任何一個都會讓其餘同號分支的 CI 變紅**。於是兩個月累積 19 個 open PR，一個都合不進去。

所以同樣是「instance 提案教訓」，兩邊的做法不同：

- 工程紀律 → 直接開 `lesson/{instance}/{slug}` PR，照舊。
- agent 設計 → 寫一個**不帶編號**的檔案進 `lessons-inbox/`，編號由每週整併器指派，
  因為只有它一次看得到全部待處理的項目。

這條規則本身寫在 `PATTERNS.md` §43（有編號的共享型錄不能由平行作者各自追加）。

## 三、四個節奏

| 節奏 | 誰跑 | 時間 | 做什麼 | 會不會改檔案 |
|---|---|---|---|---|
| 夜間 dream | 每個 instance 自己 | 各自設定（gpa 03:00 且 72 小時節流、intel 18:30） | 整理**自己的**記憶 | 會，只改自己 repo |
| 週整併 | `personal-agent-factory` | 週日 09:00 | 把累積的教訓併進 `PATTERNS.md` | 會，開一個 PR |
| 週 routine | 每個 instance 自己 | 週日 11:00 | 重算衍生檔案、跑 eval、留快照 | 會，只改自己 repo |
| 週體檢 | `project-agent-factory` | 週日 12:00 | 量全部 repo 的健康度 | **不會**，只量不改 |

時間是刻意錯開的。整併器排在 09:00，所以 12:00 的體檢報告量到的是整併跑完之後的積壓深度，
而不是它自己造成的積壓。

### 為什麼體檢報告不准改東西

`framework/scripts/fleet-bloat-report.py` 的 docstring 自己寫了原因：一個以刪除為目的的週期性工作，
會製造「這週總得刪點什麼」的壓力。而且不可逆的那一類是真實存在的——蒸餾過的 dream 報告和
ingest 狀態只存在磁碟上，不在 git 裡。所以節奏負責**偵測**，瘦身維持成一個被審查過的變更。

同一個理由也擋掉了「每週讓 LLM 去找新論文」這種工作。給一個排程工作「去找點新東西」的任務，
會逼它為了讓這次跑完看起來有產出而硬塞邊際內容。

## 四、Dream 的六個 phase

樣板在 `framework/scripts/dream.md`，每個 instance 複製後改參數。以下是流程和每一步存在的理由。

### Phase 0 — 先對 ground truth 校正

STM 裡的 `status:` 落後現實。先跑 `reconcile-jira.py --apply`（或該 instance 對應的 ticket 系統），
把已經關掉的 ticket 翻成 `completed`。**先校正再整理**，否則後面整個 pass 是在整理過期的世界。

### Phase 1 — 增量定位，不要讀每個檔案

讀四個 `_index.md`（STM、LTM、archive、journal），找出上一次 dream 的日期，
然後只把這些檔案列入工作集：

- frontmatter `updated:` 在上次 dream 之後的 STM
- Phase 0 剛翻成 `completed` 的
- `distilled: false` 的 journal

用 grep 讀 frontmatter，不要整檔讀。每晚讀完所有 STM 加 LTM 在超過約 50 個檔案之後就不可行，
這條管線以前就是這樣炸掉的。

### Phase 2 — 分類訊號

每個檔案歸成一類：`completed`、`lasting_insight`、`approaching`、`stale`、`overlap`、
`undistilled_journal`。分類本身要寫進 log，因為後面每一個操作都由分類決定。

### Phase 3 — 整併，九個操作

1. **蒸餾 journal** — 把 `distilled: false` 的 journal 裡可泛化的洞見抽進 LTM，然後把
   frontmatter 翻成 `true`。**只有 dream 會寫 LTM**，工作中的 session 一律不直接寫（`framework/RETRIEVAL.md`
   的 write-back 表）。操作 2 和 6 也寫 LTM，一樣只在 dream 裡發生。
   這一步裡面附帶判斷：這條教訓是不是跨 instance 通用？是的話走第二節的兩條 lane 之一送回工廠。
2. **抽取** — `lasting_insight` 的 STM 把 Lessons Learned 抽進 LTM。先 grep 目標檔，別重複。
3. **合併** — `overlap` 的檔案併成一個，保留所有獨有內容，刪掉多餘的。刪之前先列出兩個檔案支撐哪些判斷，確認合併後的檔案還支撐每一個。
4. **更新** — 修正過期的相對日期和事實，更新 `updated:`。
5. **解消矛盾** — 兩個檔案講的不一樣，能對 ground truth（票系統、repo、DB、log）查的就去查，留下 ground truth 顯示的那個；查不到才信比較新的檔案。兩種情況都寫一行解消說明，並寫明是查證還是信了較新的檔案。
6. **升級** — 同一個模式出現在 3 個以上 STM，就建一個 LTM 檔把它統一起來。
7. **跨 ticket 回顧** — 距離上次回顧已經有 5 個以上 STM 達到 `completed`，就把那 5 個的
   Retrospective 一起讀，找系統性的模式。
8. **封存** — STM 符合 `completed` 且 `updated` 超過 30 天且 `score < 0.1` 就移進 `archive/`。
   journal 符合 `distilled: true` 且超過 30 天就移進 `archive/journal/`。
   還被 LTM 規則或未結的票引用的檔案不封存，並寫進 dream log。
9. **遺忘** — 已封存的檔案符合 `score < 0.05` 且超過 180 天且不屬於永不遺忘的類別，才永久刪除。
   還被 LTM 規則或未結的票引用的檔案同樣不刪。

操作 1 到 7 是**精簡**，8 和 9 是**瘦身**。兩者分開的理由是可逆性不同：合併和抽取都還留著內容，
刪除不留。所以遺忘的門檻同時要過三關（分數、年齡、類別），而不是任何一關。

**只做 delta，絕不整檔重寫。** 整檔重寫是 context 塌縮的典型路徑，
ACE 2025 量到一份 18k token 的 playbook 在一次重寫之後剩下 122 token。
唯一的例外是明確標成自動生成的檔案（`failures.md`、`rules.md`、`_index.md`）。

**精簡和瘦身都照第一性原理做**（Leo 指令 2026-12-18，`framework/FIRST-PRINCIPLES.md`）。記憶存在的目的，是讓 agent 之後做對判斷。
所以蒸餾的教訓寫成三件事：被違反的條件、既有檢查為什麼沒看到、補上的機制，不寫成事故經過。
合併之前先列出兩個檔案支撐哪些判斷，確認合併後的檔案還支撐每一個。
矛盾能對 ground truth 查的就去查，不直接信比較新的檔案。
還被 LTM 規則或未結的票引用的檔案，不封存也不遺忘。STM 修剪之前，要確認被移走的內容裡，之後判斷要用到的事實都已經搬進 `## Current state`。

### Phase 4 — 重算分數、重建索引

跑 `framework/scripts/memory_scoring.py`。它做自動連結、重算分數、重建所有 `_index.md`。
這支是正典實作，`paf audit` 會檢查每個 instance 用的是 symlink、wrapper 還是漂移的副本。

### Phase 5 — 寫 dream log

寫進 `logs/dream-YYYY-MM-DD.md`：校正結果、訊號分類、九個操作各做了幾次、分數統計、觀察。
這份 log 是下一次 dream 判斷「上次跑到哪」的依據，也是週體檢判斷這個 instance 有沒有停掉的依據。

## 五、分數怎麼算，為什麼這樣算

`framework/scripts/memory_scoring.py` 有**兩套公式**，由各 instance 的 `.agent-factory/instance.json`
`index_style` 決定。要調參數或 debug 分數之前先確認自己在哪一套，兩套的差別不只是係數。

**`index_style: "code"`**（`industry-intel-code-agent`、`job-applier-code-agent`、
`photo-farm-agent`、`vibrant-america-working-agent`）：

```
score = (base_weight × recency × link_boost × urgency_boost) / 8.0

base_weight   = frontmatter 的 base_weight 欄位，預設 0.9（不查 category 表）
recency       = LTM 固定 0.99；其餘 exp(-天數 / 半衰期)，stm 30 天、archive 180 天
link_boost    = 1 + 0.1 × min(被連入次數, 20)
urgency_boost = 1 + 0.15 × (urgency - 1)      urgency 取 1 到 5
```

**`index_style: "personal"`**（`general-personal-agent`、`investment-playbook`、`time-coach`）：

```
score = (base_weight × recency × link_boost) / 8.0

base_weight = 依 category 查表，work 0.9、finance 0.8、health 0.7、education 0.7、
              project 0.7、personal 0.6，查不到用 0.7
recency     = exp(-天數 / 半衰期)，stm 30 天、ltm 180 天（LTM 也會衰減，沒有固定值）
link_boost  = 同上
沒有 urgency_boost
```

三個共用的因子，各自對應一個真實的判斷：

- **recency 用指數衰減而不是線性**，因為記憶的價值掉得快、但不會掉到零。
- **link_boost** 讓被很多檔案引用的東西留下來。一個沒人連進去的檔案，通常也沒人會去讀。
- **除以 8.0** 只是把結果壓進 0 到 1 的可讀區間，沒有別的意義。

兩套分歧的兩個地方值得知道原因：

- **code 模式的 LTM 固定 0.99，personal 模式的 LTM 用 180 天半衰期。** code instance 的 LTM
  是蒸餾過的工程規則，不該因為放久而變得不重要；personal instance 的 LTM 混著會過期的生活
  事實，所以讓它衰減。
- **只有 code 模式有 urgency_boost。** 它是給還沒被引用、但有硬期限的東西的手動逃生口。
  personal 模式的緊急程度靠 `deadline` 欄位驅動，不走分數。

分數唯一的用途是**排序和決定封存／遺忘的門檻**，不是拿來回答問題的。檢索深度由問題的形狀決定
（`RETRIEVAL.md` 的 question → depth 對應表），不是由分數決定。

## 六、一條教訓的完整路徑

**先講清楚這是哪一種路徑。** `lessons-inbox/` 這條 lane 在 2026-12-13 才上線，
所以到寫這份文件為止，**還沒有任何一條教訓走完過全程**。現有的 44 條 pattern 都是舊 lane
（instance 自己開 PR 改 `PATTERNS.md`）進來的，§36 `capture-lane-completeness` 的 source
是 2026-11-08，比 inbox 早一個月。下面用它的內容當例子，但標清楚哪幾步是它當初真的走過的、
哪幾步是新 lane 從今以後會走的。

```
1. 某個 session 發現「一個 capture lane 可以每個指標都綠、同時丟掉 84% 的輸入」   [舊=新]
2. session 結束時寫進 journal/（L3a），distilled: false                          [舊=新]
3. 當晚 dream 的 Phase 3 操作 1 讀到它，判斷這是 agent 設計層級、換 domain 仍成立   [舊=新]
4. 舊：dream 自己猜下一個空編號，改 PATTERNS.md，開 lesson/{instance}/{slug} PR
   新：dream 寫一個不帶編號的檔案進 lessons-inbox/，一樣開 lesson/{instance}/{slug} PR，
       但完全不碰 PATTERNS.md                                                    [分歧]
5. 兩邊都把一行摘要 append 到自己的 .agent-factory/manifest.json lessonsLearned[]  [舊=新]
6. 舊：等人工批次處理（實測結果是平均 35 天，最久 64 天，19 個同時卡住）
   新：週日 09:00 整併器一次讀完所有待處理的，分群、指派編號、改 PATTERNS.md、開一個 PR [分歧]
7. 另一家族模型審查整併 PR，取得共識且 CI 全綠之後自動合併                          [新]
8. 合併時整併 PR body 的 Closes #N 把被消化掉的 lesson PR 一起關掉                 [新]
9. 下一次 pattern-audit 會看到各 instance 的 patternsInherited[] 落後，提出 backprop 建議
```

第 4 步兩邊都開 PR，差別只在**檔案放哪裡、誰指派編號**。整併器的 `build_packet()` 會把每個
open 的 `lesson/*` PR 連同完整 diff 一起餵給模型，所以 inbox 檔案放在 PR 裡就讀得到，
不需要先合進 `main`——這很重要，因為 `AGENTS.md` 禁止直推 `main`。

第 6 步是整個改動的重點：舊路徑的「等人工批次處理」沒有排程、沒有量測，所以它安靜地累積了兩個月。

### source 欄位為什麼是硬性要求

dream 會攝入 agent 自己沒有撰寫的外部文字——信件串、抓來的網頁、issue 留言。
如果一個被污染的指令可以偽裝成「經驗」通過蒸餾，它就會變成正典規則，而且全程沒有人看過。

所以防線放在**內容層**：每一條被晉升的 pattern 都必須帶可追溯的來源（具名 instance 加上有日期的
artifact），整併器拒絕晉升追不到來源的教訓，`tests/test_factory_patterns.py` 在 CI 斷言這件事。
這是為什麼整併 PR 可以照 `zone: "autonomous"` 自動合併，而不需要多一道人工閘門
（Leo 指令 2026-12-10，merge 的閘門是雙模型共識）。

## 七、這套系統怎麼防止自己說謊

前面每一環都有一個共同的失敗形狀：**一個產出成功訊號、但其實什麼都沒做的步驟**。
以下是已經踩過並且已經補上機制的幾種。

| 失敗形狀 | 真實案例 | 現在擋它的東西 |
|---|---|---|
| 排程工作安靜地死掉 | 2026-06 連續八次 3AM dream 失敗，機器剛醒沒網路，沒 log 沒通知 | `run-dream.sh` 等網路、重試三次、最後失敗推播 |
| 有生產者沒有消費者 | 19 個 lesson PR 累積兩個月，夜間生產者每晚回報成功 | 週整併器；體檢報告量 lesson PR 積壓深度 |
| 掃描讀本機工作樹，報出虛構的現況 | 體檢報告說某 agent 四週沒 dream，實際上是本機 checkout 落後 1,292 個 commit | 一律 fetch 後讀 `origin/<branch>`；clone 落後本身成為 finding |
| 看不到就當成健康 | 有些 repo 把 `logs/` 和 `.agent-factory/` 放進 gitignore | 那些 repo 回報 `unknown`，絕不回報 `clean` |
| 用檔案存在當成行為發生 | `--collect-only` 回報 watcher `ok`，但那個 plist 從來沒被載入 | 改問 `launchctl list` |
| 量測失敗被當成量測結果 | `git` 指令失敗回傳空字串，和「沒有東西」無法區分 | `git_ok()` 分開回傳成功與否；掃到的 repo 少於下限就失敗退出 |
| 推播失敗被記成成功 | heartbeat 看 token 在不在就記 `notify_ok: true` | `notify()` 回傳實際投遞結果 |

共通的原則：**一個檢查不能拿 artifact 當成它要證明的行為**。
plist 檔案不是執行中的工作，空輸出不是空結果，token 存在不是訊息送到。

另外有一條是給自動化本身的：整併器的 LLM turn 讀的是不可信文字，所以它跑的時候
沒有 Bash、沒有 MCP、工具按路徑限定在一個拋棄式 worktree 內、環境變數裡的推播 token 和
共識簽章金鑰都被清掉。所有 GitHub 的寫入動作都在 Python 這一側，不在模型 turn 裡。

## 八、現在的狀態

跑著的排程（這台機器，2026-12-13）：

- `com.general-personal-agent.dream` — 03:00，72 小時節流
- `com.industry-intel-code-agent.dream` / `.weekly` — 18:30 / 週日 11:00
- `com.job-applier-code-agent.dream` / `.weekly`
- `com.personal-agent-factory.lesson-consolidator` — 週日 09:00
- `com.project-agent-factory.fleet-report` — 週日 12:00

沒跑的：**共識 watcher（`paf watch-prs`）在這台機器上沒有排程**。
它是 19 個 PR 沒人讀的另一半原因（另一半是缺共識 marker，已修）。
整併器每次跑完都會檢查這件事，缺了就把該次 run 報成失敗而不是靜默成功。
要裝的話跑 `paf install-watcher --workspace ~/personal_project`；
不裝的話，整併 PR 每週會開出來，但要人工驅動共識。

量測得到、還沒處理的：

- 九筆 instance manifest 的 `lessonsLearned[]` 標著 `promotedToPattern: false`，
  但內容其實都已經在 `PATTERNS.md` 裡，最舊一筆 2026-04-27。
  `pattern-audit` 會一直重複標記它們。該由各自的 dream 翻（CORE 第 4 條，不寫別的 agent 的記憶）。
- `nap` 和 `photo-farm-agent` 宣告了 dream pipeline，但本機看不到任何 dream log。
- `vibrant-america-working-agent` 的本機 checkout 落後 1,292 個 commit、358 個檔案未提交。
- writing-voice 的基準凍結在 2026-11-11 那次量測。重量需要的語料在公司那台 Mac。

## 九、要改這套系統的時候

| 想改什麼 | 改哪裡 |
|---|---|
| dream 的 phase 或操作 | `$FACTORY/framework/scripts/dream.md`（樣板），然後各 instance 自己的副本 |
| 分數公式、半衰期、封存門檻 | `$FACTORY/framework/scripts/memory_scoring.py`（正典實作，instance 用 symlink 或 wrapper） |
| 工程紀律的新教訓 | `$FACTORY/framework/ENGINEERING-LESSONS.md`，開 `lesson/{instance}/{slug}` PR |
| agent 設計的新教訓 | `personal-agent-factory/lessons-inbox/`，不要碰 `PATTERNS.md` 的編號 |
| 體檢報告量什麼 | `$FACTORY/framework/scripts/fleet-bloat-report.py`，記得加對應的測試 |
| 整併器的行為 | `personal-agent-factory/scripts/consolidate-lessons.py` |
| 規則的強制層級 | `$FACTORY/framework/ENFORCEMENT-LADDER.md`，7 階由強到弱，寫成文件是最弱的第 7 階 |

最後一條最常被忽略：把一條規則寫進文件，是強制階梯的**最低**一階。
真正會被遵守的是能在使用點攔下來的東西——hook、CI 斷言、型別、啟動時失敗。
`PATTERNS.md` §16 用一次 canary 測試量過這件事：同樣的教訓，只有懶載入文件時 0/3 被遵守，
接上常駐、攔截、按需注入三層之後 3/3。
