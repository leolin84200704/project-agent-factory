# Engineering Lessons — 通用工程紀律

> 跨專案工程行動判準（只留動作與觸發條件，歷史事故留在 git 與 PR）。
> 條目上限與防雜草門檻由 `framework/checks/rule_hygiene.py` 在 CI 強制檢查。

## 驗證紀律

- **零行為變更重構的 golden spec 須釘住所有失敗與降級路徑** — 每個下游各寫一個失敗案例並比對全回應，防副作用順序改變。適用: 並行化、提前發送、換傳輸路徑。
- **Test before push** — enforced-by: `framework/githooks/pre-push` + `validate-git-push.sh`。
- **Verified means live, not mock** — 勿把 mock 測試說成線上驗證；prod 行為結論須以真實 DB 或部署服務重現。
- **Auth 須逐一 surface 打無憑證、壞憑證與真 issuer 好憑證** — 每個 HTTP／RPC／環境副本分開測；缺 token 應省略標頭並計數，禁送空字串。適用: 改 auth 或切 enforce。
- **Verify peer-observed state** — 修網路或生命週期問題時，驗證對端可觀察狀態（session／connection 數），不只看己方 log。
- **Rolling deploy 完成判準綁新 pod 身分與內容** — 須確認目標 image 的新 pod ready，並 exec 驗證編譯產物含新變更，不依賴混入舊 pod 的 `readyReplicas`。
- **冷啟動首發業務請求為獨立驗收項** — 對每個新 pod 打第一發業務請求驗回應（health 200 不算），抓 lazyConnect 與連線池預熱缺陷。適用: rolling deploy 或連線設定變更。
- **並發 merge 後須驗實際 serving 版本 digest** — 連續 merge 可能由舊 build 覆蓋新映像；收尾核對線上 revision／image digest 對齊目標 commit，不只看 build 綠燈。
- **Batch DB verify 100%** — 批次 INSERT／UPDATE 後全量驗證所有受影響列，絕不抽查。
- **遷移跳過列須逐類打過消費端 API** — backfill 出現 skipped／ungroupable 時，每類各取一筆打前端讀寫 API 確認可操作才結案。適用: 資料遷移與 backfill。
- **Staging 驗收須覆蓋盤點出的每類邊界資料** — 缺欄位、無法分組、測試資料至少各取一筆走完整流程，不只驗 happy path。適用: 資料遷移或新 API 上 staging。
- **JOIN scope reverse audit** — prod UPDATE-WHERE-JOIN 後用更廣條件反向 SELECT 查漏網列；防 SQL `NULL = NULL` 靜默漏掉。
- **盤點缺漏須對齊應有全集，不從錯誤 log 反推** — 先建上游應有全集再 diff 實有產出；crash、race 蓋寫與靜默丟棄不會留錯誤 log。適用: 缺單排查與 backfill 驗收。
- **End-to-end equivalence before swap** — 替換 RPC 或服務實作前逐欄 diff 新舊輸出；proto 相同不等於 marshalling 相同。
- **第三方通道須做真實收發 round-trip 驗活** — 發送成功不等於通道正常；部署收尾收發各一則，並監控第三方狀態（如 webhook 查詢）自癒漂移。適用: bot、webhook、推播。
- **存量資料違反現行設定先定年再疑引擎** — 先確認寫入當時生效設定（無 audit 時可用 surrogate key 順序判別是否整批重建），再查驗證程式；設定表應具 updated_at。
- **安靜觀測窗不是故障或無副作用證據，須量輸入端** — 先量該窗上游事件數與 consumer lag（即時擷取防短 log 保留期），並以同源獨立觀察者證明觸發數大於零。
- **查無錯誤前先校準 log 平台的 severity 欄位** — 先找一筆已知 5xx 或例外確認實際索引欄位再查詢；server 乾淨但用戶失敗時改看瀏覽器 DevTools 排錯（如 CORS）。
- **寫 settings fallback 前先量測「未設定」的物理形態** — 先對 DB 做 GROUP BY 盤點缺列、空字串、字面 null 與 inactive 分佈，並對齊既有 reader 語意。
- **呼叫既有 helper 前先讀實作，防空 stub 假成功** — 宣稱有副作用卻無實際 IO／client 呼叫即為 stub；接手前先補真實作、timeout 與行為級測試。
- **判非決定性元件退化前先量同輸入重複變異帶** — 固定輸入重跑 N 次建立基線區間，單點趨勢線分不出退化與雜訊。適用: 模型換版、生成品質與告警閾值設定。
- **相信評測回歸前先用已知正解回灌驗 grader** — 出現 0%／100% 極端值時先證明判定條件可被滿足（查 parser 跳脫字元）並保留原始失敗輸出。適用: 自動評測與 CI 斷言。
- **Fail-open 的 gate 須獨立計數並區分未檢查態** — 記錄 `gate_unavailable` 與 `gate_passed` 兩種狀態，對 fail-open 佔比設告警，防依賴故障時全量放行卻無感。
- **嚴重性須綁每輪成功產出計數，不看錯誤行或 log mtime** — 批次與含 retry 的排程先讀 persisted／delivered 筆數（為 0 才是事故），不以錯誤有無或 log 更新時間判健康。
- **中介層自報失敗原因不算根因，須撈單筆簽名與 live probe** — 逐筆查原始失敗錯誤碼與欄位，並以同路徑 probe 排除永久性故障，不信 breaker／wrapper 摘要字串。
- **綠燈手動 probe 僅證明自身環境，須控住差異軸** — 列出手動重跑與失敗排程的環境差異（觸發路徑、電源、網路、併發、時鐘），未控住的軸不得寫入根因。
- **上線前驗證輸入須還原 prod 呼叫形狀與資料量** — 換模型或改 prompt／gate 時按真實多輪 tool 呼叫與實際資料大小 replay，不以單輪小假資料當通過證據。
- **預算截斷的批次比到達率與處理率，不看剩餘量** — 量進場候選池總數、比較到達率與處理率並看至少三點趨勢；失敗未標記會使池子重複膨脹。適用: 有配額上限的批次作業。
- **多子系統同時異常先按呼叫端分組查共同依賴** — 一次全量盤點所有消費端避免一因辦成 N 案；修復共用依賴後重放隔離表與重試耗盡的資料。適用: 多處異常併發。
- **DI 圖須經真容器解析再 push** — enforced-by: `githooks/pre-push` (`nest-di-smoke.sh`) + `validate-git-push.sh`。
- **產生式 client 的 wrapper 須留載入真 IDL 的 spec** — 用 IDL 原名呼叫並以真 loader 產生 stub 斷言 `typeof === 'function'`，不靠手寫 mock 猜 camelCase 命名。
- **健康指標必須僅由被監測者單獨寫入** — 停擺檢查須綁被測元件獨佔的輸出檔或時間戳，禁止用多元件共寫的聚合索引當 liveness 訊號。適用: staleness／heartbeat 監控。
- **症狀神似舊事故仍須重證機制，不繼承舊根因** — 先證明嫌疑元件連得上並驅動故障資源，時間吻合與舊案結論只當假說。適用: 症狀雷同或與重啟重疊時。
- **修下游缺欄位前先驗本端 DTO 序列化與下游消費碼** — 確認本端對外 payload 確實輸出該欄位，並讀下游程式碼核對實際讀取鍵名。適用: 跨服務欄位遺失排查。
- **驗證查詢先以反例測會失敗，基線用遞增 ID 不用時間窗** — 確認空輸入與反例不會誤過、查詢條件綁 `id > baseline` 且指令不接無 pipefail 的管線。適用: 線上驗證查詢。
- **非致命 catch 路徑亦須計成功數且上線必驗非零** — best-effort 呼叫須留成功計數並對連續為零告警，新增指標時實跑正例確認遞增。適用: 吞錯降級同步與蒸餾任務。
- **斷言旗標或守門生效前先查全部活著的寫入點** — 只看讀取分支不算驗證，須追出所有實際寫入與更新時機，無寫入者的守門恆不觸發。適用: 去重鎖、快取與權限旗標。
- **退役介面須看完整保留窗的呼叫者組成與預告期** — 依最長保留期逐日流量辨識呼叫端並發含期限公告涵蓋月度批次，不憑短期零流量刪除。適用: 舊路由、欄位與設定退役。
- **部署後錯誤下降先視為重啟效應，改驗重啟不變指標** — 排除連線重置與快取清空後，驗受改動路徑的請求回應配對數與輸出一致性。適用: 部署後宣稱修復或無害。
- **歸因流量來源須綁排他特徵，不憑共用版本號或易主位址** — 用專屬憑證身分或獨佔路由確認呼叫端；用 IP 須先驗全時段未回收易主。適用: 存取日誌歸因與盤點。
- **改生產端輸出結構時須把產出餵進真實消費端函式驗收** — 除了斷言格式，直接呼叫下游實際解析或讀取函式確認讀出正確。適用: 換 client、改映射器或事件結構。
- **前後測試比對須核對實際執行套件與斷言總數** — 確認改後執行數不少於改前且無套件因缺依賴被跳過，不只比失敗清單。適用: 證明改動無回歸時。
- **以 staging 綠燈當上線證據前須三項對齊** — 核對映像含目標 commit、設定未被部署層環境變數覆寫、下游指向 staging 副本。適用: staging 驗收作為 prod 切換依據。
- **多源交叉驗證前先確認上游獨立，並用單環境獨有紀錄鑑別** — 共用同 DB 的兩端點只算一票；裁決環境錯接須查僅存單一候選環境的紀錄。適用: 跨服務資料不一致排查。
- **查外部要求歸屬須回讀原始郵件或留言，不讀衍生紀錄** — DB 列與設定檔會繼承誤讀；打開原始討論串核對寄件網域與上下文。適用: 確認夥伴授權或需求出處。
- **審核合作夥伴產物以當初交付的規格書快照為準** — 對方符合發出規格而我方解析器拒收屬我方缺陷，分開列管；對外發規格必留版本快照。適用: 外部串接樣本驗收。
- **對線上寫入端點做預期 401／403 測試前先唯讀驗權限** — 先查 token 角色聲明或打唯讀端點確認無權限，防誤假設造成真實落庫。適用: 預演或正式環境權限拒測。
- **跨服務移植環境變數分支前先查目標各環境行程實值** — 同名變數在不同服務啟動值可能不同；先查線上 process 實值並從外部打請求驗收。適用: 搬移功能開關或權限閘。

## 變更範圍紀律

- **原始碼命中不等於活呼叫端，先追到可達 entrypoint** — 往上追到 route／scheduler／consumer 且未註解改接才算活呼叫端，否則為刪除題；先讀父單與姊妹單排除已退役範圍。
- **禁止跨環境硬編碼 URL 預設 fallback** — enforced-by: `framework/checks/dune_lint.py (DUNE002)`。
- **Config coupled with code** — 新增任何 `process.env.X` 或設定鍵時，同變更一併更新部署 config（yaml／ConfigMap）並明列清單。
- **Schema migration before deploy** — 非 ORM-managed prod DB 加欄位須先套 ALTER 到 prod 再部署，防整個 model 讀取全敗。
- **Staging schema 先於 push-to-deploy PR** — merge 即部署的分支開 PR 前先將 additive migration 套到 staging，PR body 只標記 prod ALTER 須先於 main merge。
- **Audit callers when adding fallback** — 加 fallback 時同 PR 掃描遷移所有同類 caller；revert 單一服務時同步盤點同機其他同類風險。
- **Sync sibling encodings of an invariant** — 改邊界或值語意時，同函式內顯示、驗證、查詢與搜尋邊界改用單一來源同步更新，測試不 mock 共用路徑。
- **Migrate all readers, no mirror** — 替換 source-of-truth 時遷移所有 reader（含通用 DTO mapper）後停寫舊 store，不留雙寫 mirror。
- **Rollback 有爆炸半徑，切換前先推目標 offset 並清孤兒 job** — consumer group 切回前先將目標 committed offset 推至 high watermark 或明確認列重放風險；重啟後補跑中斷的 in-flight job。
- **大改動按 revert 邊界拆成三個獨立 commit** — 依序拆為：(1) 未接線新能力與測試、(2) 呼叫端接線、(3) infra／config／依賴，防 revert 風險片時誤退安全程式碼。
- **破壞性清除指令執行前一刻須重讀狀態並先留暫存 ref** — reset／restore／clean／rm 前即刻比對批准清單，差異就停問，並先存 stash 或暫存 commit 確保可回復。
- **Capability flag enables a pipeline** — backfill 或開 flag 前先確認下游 pipeline 相依設定齊備，防開關打開仍中斷。
- **Update 契約接受欄位須與 handler 寫入清單逐一對帳** — 衍生自 create 的 update DTO 不得靜默吞掉不支援欄位；移除出契約或明回 4xx 指向正確入口。
- **變更建構子或函式簽名時全倉 grep 含測試輔助函式** — 同步更新所有 `new` 與測試工廠，並用 CI 同級型別檢查跑過測試檔再推。適用: 本地 build 排除測試檔時。

## 設計判斷

- **延遲估算看關鍵路徑，不看單跳** — 加速某跳前確認未與更慢兄弟並行；並行時省下的僅為與最慢者差值。適用: p95 優化排序與預估。
- **診斷放 agent 層、app 只記裸事實，短 TTL 證據即時快照** — 失敗原因推理放 agent 寫回 detail 欄免反覆部署；容器 log 等短壽命證據須在偵測當下落地留存。
- **Prefer stable id over name matching** — 有唯一 ID 可用時絕不用顯示名稱比對，主動改用穩定 ID。
- **關鍵依賴禁綁移動標籤，且對產出形狀加量化斷言** — 固定模型／映像／API 版本號，並對輸出長度、分數或結構加 guard 與告警防原地換版漂移。
- **Owner-scoped, not actor** — 解析 timezone 或個人設定用資源擁有者 ID，不用 JWT actor ID，防 admin 代操作錯讀。
- **Cleanup filter scope** — prod DELETE 的 WHERE 須嚴格綁定當次操作範圍（時間與明確 ID），絕不放寬條件。
- **No overgeneralize from single case** — 抽離通則前先 grep 多個案例確認共同成因，不憑單案外推。
- **Headless LLM CLI 純文字任務須顯式關閉工具與 harness context** — 呼叫 `claude -p` 等做純文字／JSON 轉換時關閉工具與空 MCP config，並查 `--output-format json` `usage` 驗證省量。
- **長任務重跑與中斷判準須綁已落盤產物，不看通道狀態** — 重跑前先查輸出檔、commit 或 terminal 狀態列是否存在並保持 idempotent；寫入逾時須另開連線重讀狀態，禁盲目重送。
- **排程觸發的 handler 失敗須回非 2xx** — 禁回 2xx 夾帶 `success:false`；排程器只憑狀態碼觸發重試與告警。適用: HTTP cron／webhook handler。
- **非 always-on 宿主上的排程須取得喚醒保證且 breaker 用時間窗** — 顯式啟用 scheduled wake／keep-awake，並以時間窗或長退避取代連續次數中止，防休眠窗燒光重試額度。
- **Idempotency key 不可被 terminal failure 永久鎖死** — 處理中／成功回 duplicate；terminal failure 以 status-gated 原子 UPDATE reclaim 重跑；先扣款者須即時持久化憑證供 replay。
- **禁止未接 `.catch()` 的浮動 `void promise()`** — enforced-by: `framework/checks/dune_lint.py (DUNE001)`。
- **選上游端點時比壞輸入的失敗形狀，優先選大聲報錯者** — 動工前對候選路徑測正確、語法錯、資源不存在三輸入，淘汰回 200 合法空殼的靜默路徑。
- **剛更新的 spec 須先實打驗形狀；200 缺承重欄位要降級成 unknown** — 先用真憑證核對回應結構；缺關鍵欄位時記 warn 並回顯式 unknown／null，禁以 `?? false`／`?? 0` 補預設值。
- **接外部擁有的詞彙表時禁用封閉 switch，改正規化並保留大聲 default** — 剝離已知修飾前綴／後綴比對基底並對未知值記 ERROR log；查其他消費者實作對齊既有語意。
- **對外自動交付粒度用對方看得懂的成品單位，不用內部單位** — 交付條件以成品應有集與已完成集的集合運算判定（配冪等 key），組別設定用集合非布林。
- **共用配額瓶頸須先比對單位成本降幅與總吞吐增幅** — 單段降本 N 倍卻只小幅提速時，瓶頸在共用同配額的其他消費者；清 backlog 改錯峰獨佔執行。
- **複製紀錄轉手新擁有者時逐欄區分 owner-bound 與 entity-bound** — owner-bound 欄位須在交易外重新推導，推導不出就清空記 warn，絕不保留舊擁有者值。
- **對外文字禁留佔位符** — enforced-by: `framework/hooks/validate-outbound-placeholders.sh`。
- **Caller 可自行修正的輸入錯誤回 4xx 並用對方詞彙說明** — 合法輸入無結果屬拒絕非崩潰，附可引用錯誤碼且不洩漏內部 ID。適用: 對外 API 錯誤路徑。
- **記憶 dedup／merge 須證不縮水並監控總 bytes** — 相似度分母禁用新項目長度，命中時取聯集或較長者而非覆蓋，監控總位元組數防迴圈有損壓縮。
- **硬上限預算須做 pre-flight 預估，不可做完才累加** — 用已完成單位實績預估下一輪成本，超限即不啟動，避免每輪必超一個單位。適用: token／費用／時間上限迴圈。
- **NestJS `@Injectable` 可選依賴須 `@Optional() @Inject(TOKEN)`** — enforced-by: `dune_lint.py (DUNE003)`。
- **容器 PID 1 runtime 收到 SIGTERM 須自行呼叫 exit** — 勿依賴框架移除 handler 後再自發訊號（kernel 在 PID 1 會忽略），避免卡到 SIGKILL。適用: 容器 entrypoint 改直跑 runtime。
- **Retry 分類器須含 transport 錯誤且未知錯預設可重試** — 納入 `fetch failed`/`ETIMEDOUT`/`ECONNRESET` 等無狀態碼錯誤，並讓補救查詢涵蓋所有中間失敗狀態。
- **LLM judge 須注入與 generator 同等的完整 grounding** — 每個評審呼叫點獨立注入今天日期與完整證據上下文，防正確事實被誤判幻覺而 false-HOLD。
- **權威查詢暫時失敗應拋錯重試，禁退回合法形狀的猜測值** — 驗收時核對產物內容與權威來源，不單看投遞狀態。適用: 外部查詢降級路徑設計。
- **多方決策看似衝突時先按呼叫者與憑證類型列矩陣比對** — 同列出現相反要求才屬真衝突，避免把不同預設情境誤當矛盾。適用: 權限與錯誤處理分歧。
- **新增端點前先盤點同服務既有 HTTP／RPC／CLI／佇列入口** — 方案須載明既有入口為何不足，避免重複造輪。適用: 規劃新 API 或管理腳本前。
- **讀取失敗與查詢為空須分型別，禁將失敗空集傳入寫刪端** — enforced-by: `framework/githooks/pre-commit (guard 3)`。
- **排程防重鎖重試總時長不得超過任務執行時間** — 搶不到即放棄或令租約涵蓋整個時窗，並驗每輪跨副本啟動總次數為 1。適用: 多副本排程分散式鎖。
- **判斷現行動作身分須讀綁在當前版本的紀錄，不從歷史推斷** — 來源衝突時要求明確指定，維持 fail-closed。適用: append-only log 或 PR marker 身分判別。
- **核心邏輯與 IO 外殼分離（Functional core / imperative shell）** — 決策與轉換寫成無時鐘、無 IO 的純函式，外殼只負責串接外部呼叫以利廉價窮舉測試。
- **邊界直接解析成合法型別（Parse, don't validate）** — 在輸入邊界轉成無法表達非法狀態的型別，避免下游重複防禦或傳遞未驗原值。
- **依賴接縫由外部注入並驗證可觀察行為** — 時鐘、ID、client 與 env 由參數注入，寫測試骨架先驗對外行為而非內部呼叫順序；骨架卡關代表設計缺接縫。

## 流程紀律

- **Smoke 環境須由 gate 隔離控制，不靠 dotenv** — enforced-by: `githooks/lib/nest-di-smoke-preload.js`。
- **動工效能票前以現行 code 加新 trace 重驗報告前提** — 先 grep 現行碼並抓新 trace 核對 N+1 與 hop 次數，再排優先序與估效益。
- **匹配不到目標的守衛須大聲失敗，不可靜默通過** — glob／路徑型 hook、linter 與 CI gate 先斷言找到目標數大於 0 並印出搜尋路徑；搬目錄同 PR 更新守衛。
- **共享 repo 語言與自創慣例守所有權邊界** — enforced-by: `validate-repo-language.sh` + `DUNE004`。
- **測試中發現的範圍外缺陷須當場開 ticket，不留在筆記** — 同 session 建具 owner 與 parent 連結的票並以筆記引用 ID；結案前清查無票號的 follow-up 字樣。
- **Agent 可自行建票，但標記為 Bug 的定性權在 owner** — 自行開票一律用 task／story／improvement 並註明待 owner 確認分類，獲確認才標 Bug。
- **對所有啟用中的外送通道週期性探測能力，不單靠流量告警** — 定期查 DNS 與 TCP 可達，避免低頻／休眠通道壞到下一筆真流量才發現。
- **告警掛在「最後一次成功送達時間戳」，不逐案補單點告警** — 超過該通道自然週期即告警，天生覆蓋未預見的故障型態。適用: 排程、推播與批次交付。
- **健檢者與被檢者不可共用故障域，須有獨立 dead man's switch** — 健檢產物與 heartbeat 由異故障域監看且具直達人眼路徑，同排程器兄弟 job 不可互證存活。
- **行為變更須重讀並同步對應文件才算完成** — 完成前抓最新文件核對新舊行為與每個新增 error code／status，改舊述時明註先前行為，但仍禁寫未部署能力。
- **Preserve evidence before restart** — hang 住的 pod／process 在重啟或刪除前先 dump logs 與 describe，避免根因隨 GC 消失。
- **fetch 後必讀 ahead／behind 與當前分支，再讀碼或派子 agent** — 落後就 pull 或從 `origin/<branch>` 開 worktree，派子 agent 給已確認同步的 worktree 路徑並註明 commit。
- **Check live state before migration work** — 遷移、切換或刪舊設定的同 session 須重讀 live config 並附非機密鍵名送審，筆記前置條件未重驗皆視為未完成。
- **平行工作或共用 clone 一律用 git worktree，commit／push 前重驗分支** — 避免他人切換 HEAD 導致提交落入錯分支或保護分支。適用: 多自動化共用工作區。
- **輸出顯示異常但原文無誤時，先查 session transcript 再追顯示層** — 解析自身 transcript 證明未輸出該字串，再查終端機／渲染／未追蹤本機設定檔（如終端規則）。
- **回報 grep 零命中須列明搜尋範圍，不宣稱全局不存在** — 註明已查目錄與可能遺漏的未追蹤設定；斷言上游缺欄位須對照生產端完整契約與實際回應 keys。
- **搜尋零命中先查命令 flag 並去 stderr 重導重跑** — 短 flag 分開寫不與帶值參數相鄰（防 `rg -rn` 變 `--replace`），不混用他工具選項且勿以 `2>/dev/null` 吞錯。
- **查行為變更出處用 `git log -S` 或 `git log -L`，不只看 `git blame`** — formatter 與大規模重排會覆寫 blame 作者；blame 僅作起點。
- **自組查詢回零筆前先用已知必然存在的值校準同一查詢** — 歷史查詢須用系統原輸出字串或結構欄位，防因查詢形狀不符將舊 bug 誤報成新回歸。
- **驗證規則或功能已覆蓋須搜不可猜測的專屬識別碼** — 搜 API 名、欄位名或錯誤原文而非寬泛主題詞，防將無關段落誤判成已涵蓋。適用: 去重與蒸餾。
- **絕不從登入信箱網域推導組織服務 URL 或識別碼** — 須查既有連結、API 或設定檔確認真實網域，未知就直接問。
- **判斷功能是否運作與設定位置須問 runtime，不憑 repo manifest** — 查 prod 實值與 `kubectl` 生效設定（如 `envFrom`），且絕不為消 linter 誤報刪除產品行為。
- **個位數百分比前後差異須取至少兩個獨立對照期** — 觀測值落出多期對照區間才宣稱改善或回歸；防短窗少樣本使百分位塌向中位數。適用: 效能驗收。
- **Shadow 比對須分離 `equal`、`differ` 與 `both_failed` 三態** — 切換決策僅看 `differ`，防共同下游失敗製造假阻塞或把真分歧藏起。適用: shadow 與雙寫比對。
- **Debug 從協定 header 或原始證據本身下手** — 例: 查 CORS 直接 grep `access-control-allow-origin`，不被 framework 預設 204 誤導。
- **宣稱「更乾淨」前先查隱藏相依** — 重構前確認無隱性耦合（env、cache、singleton）會被破壞。
- **依賴第三方確認的上線不可只寫 open item 就關票** — 維持未結或明定追蹤 owner、截止日與到期回滾／升級動作。適用: 我方僅能觀測送出成功的外部整合。
- **Stacked PR 合併前確認目標分支，合後驗主幹 log** — 父 PR 先合時先將子 PR 改指主幹再合，並用 `git log` 確認 commit 已進目標分支。
- **宣稱由機制強制須驗證檔案存在、實作規則且已接線** — 統一寫成 `enforced-by:` 路徑，並確認檔案存在、含規則關鍵字且已由 hook 或 CI 呼叫。
- **新增測試或檢查須同時接上自動阻擋觸發器** — enforced-by: `.agent-verify.json` + `.github/workflows/ci.yml`。
- **重設計規則或收斂資料前先在回覆正文交出現況 baseline** — 提案前於正文列出現行程式分支、原始流量分佈與平手規則，不埋進附件。
- **前置條件拒跑閘連續第二次起須主動升級告警** — 單次髒狀態拒跑可只記日誌，連續拒跑須發通知或降級唯讀，防無限停機。適用: 排程 dirty-tree 與鎖檔閘。
- **暫存檔案須指定明確路徑，禁用整棵樹 `git add`** — 不用 `git add -A` 或 `.`，提交前核對 `git status` 防掃入他人修改或產物。
- **開 PR 前雙向檢查目標分支差距，分支一律從目標分支切出** — 以 `git rev-list` 確認未雙向分岔，雙主線倉庫依目標線各切分支開單。
