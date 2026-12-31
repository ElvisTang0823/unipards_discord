# Unipards Discord Bot

以 Python 建立的 Discord Bot 起始專案。Cog 依功能分類放在 `cogs/` 子資料夾，啟動時會遞迴載入；共用設定與 UI helper 留在 `cogs/` 根目錄。分類為 `creates/`（建立卡片、投票、報名與揪團）、`notifies/`（通知與 RSS）、`channels/`（頻道）、`roles/`（身分組）、`admin/`（管理工具）及 `general/`（一般工具）。預設使用 `pgembed` 在專案內啟動 PostgreSQL 17；也可透過 `DATABASE_URL` 連線到託管 PostgreSQL。

## 環境需求

- Python 3.14.8（需有 `pgembed` 對應作業系統／架構的套件 wheel；已驗證 Windows x64 的相依安裝及資料庫 smoke test）
- Discord Bot Token
- 不需預先安裝 PostgreSQL Server 或建立資料庫

## 安裝與啟動

以下指令適用於 Windows PowerShell，請先切換到專案根目錄（能看到 `main.py` 和 `requirements.txt` 的資料夾）。

1. 確認 Python 版本並建立虛擬環境：

   ```powershell
   py -3.14 --version
   py -3.14 -m venv .venv
   ```

   第一個指令必須輸出 `Python 3.14.8`。Bot 只支援這個版本。如果已存在的 `.venv` 是用其他 Python 版本建立的，請先將它改名保留（例如 `.venv-old`），再執行 `py -3.14 -m venv .venv` 建立新的虛擬環境；確認 `.venv-old` 不再需要後，再自行移除備份。

2. 將套件安裝到剛建立的虛擬環境，並確認 `discord.py` 可以匯入：

   ```powershell
   .\.venv\Scripts\python.exe --version
   .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
   .\.venv\Scripts\python.exe -c "import discord; print(discord.__version__)"
   ```

   第二個指令會依 `requirements.txt` 安裝 Bot 所需的所有套件，包括 `discord.py`。第三個指令應顯示 `discord.py` 版本號；請使用 `.venv\Scripts\python.exe -m pip` 安裝，不要只執行 `pip install`，以免把套件裝到其他 Python 環境。

   若出現 `ModuleNotFoundError: No module named 'discord'`，代表目前啟動 Bot 使用的 Python 環境中尚未安裝 `discord.py`。請在專案根目錄執行：

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
   .\.venv\Scripts\python.exe -c "import discord; print(discord.__version__)"
   .\.venv\Scripts\python.exe main.py
   ```

   如果安裝時出現 `No module named pip`，先在同一個虛擬環境安裝 pip，再重試：

   ```powershell
   .\.venv\Scripts\python.exe -m ensurepip --upgrade
   .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
   ```

   若安裝指令失敗，先確認 `.venv\Scripts\python.exe --version` 顯示 `Python 3.14.8`，並確認安裝指令和啟動指令都使用同一個 `.venv\Scripts\python.exe`。不要用另一個終端機中的全域 `pip` 安裝後，期待虛擬環境能自動找到套件。

3. 建立 `.env`，填入 Discord Bot Token、GAS 部署網址，以及更新管理員 ID：

   如果你是從 GitHub 下載 ZIP／分支壓縮檔，`.env` 不會包含在下載內容中（它被 Git 忽略，用來避免提交 Token 和私有 ID）。請在專案根目錄執行以下指令建立自己的 `.env`：

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   將範例值替換成你自己的 Discord Token、GAS 網址與啟動通知用管理員 ID。`.env.example` 只是欄位範本，不能直接當作已設定好的 `.env` 使用。

   ```env
   DISCORD_TOKEN=你的BotToken
   GEMINI_API_KEY=你的GeminiAPI金鑰
   GAS_CONFIG_URL=https://script.google.com/macros/s/你的部署ID/exec
   GAS_BOOTSTRAP_OWNER_ID=啟動通知用Discord使用者ID
   UPDATE_BRANCH=master
   # Optional: use the hosting provider's PostgreSQL instead of embedded PostgreSQL.
   # DATABASE_URL=postgresql://USER:PASSWORD@HOST:PORT/DATABASE
   ```

   `pip install -r requirements.txt` 會安裝 Psycopg 用戶端與 `pgembed` PostgreSQL Server。未設定 `DATABASE_URL` 時，Bot 會在專案內的 `data/postgres/` 啟動 PostgreSQL 並初始化 schema，不需要預先安裝資料庫或設定連接埠。若託管平台提供 PostgreSQL，請在 `.env` 或平台環境變數設定 `DATABASE_URL`，Bot 會改連該資料庫並初始化所需 schema，不啟動內嵌 PostgreSQL。請勿將含密碼的連線字串提交到版本控制。原 SQLite 資料庫已備份到 `data/backups/bot.sqlite3`，不會匯入新資料庫。

   #### Google 試算表與 GAS 設定

   1. 建立或開啟一份 Google 試算表，進入 **擴充功能 → Apps Script**，將專案中的 [`gas/Code.gs`](./gas/Code.gs) 貼入並儲存。
   2. 在 Apps Script 編輯器選取並執行一次 `setupConfigSheet`，授權後會建立 `BotConfig` 工作表及標題列。工作表使用兩欄，第一列必須是 `key`、`value`；每個設定一列。以下是目前 Bot 使用的設定範例，可依需求新增其他變數列：

      | key | value |
      | --- | --- |
      | ARCHIVE_CATEGORY_ID | 封存分類 ID |
      | PRIVATE_GROUP_CATEGORY_ID | 私聊群分類 ID |
      | ACTIVITY_PROJECT_CATEGORY_ID | 活動討論群分類 ID |
      | NOTIFY_CHANNEL_ID | 推播通知頻道 ID |
      | ROLE_REQUEST_CHANNEL_ID | 入群資料頻道 ID |
      | ROLE_REQUEST_NOTIFICATION_CHANNEL_ID | 管理員通知頻道 ID |
      | NOTIFY_ROLE_ID | 推播身分組 ID 陣列（依 TeamUpdate、FRCblog、TBA、Bot 更新排序） |
      | NOTIFY_ROLE_EMOJI_ID | 推播面板自訂表情 ID 陣列（依 TU、FB、TBA、BOT 排序） |
      | TEMP_CHANNEL_ENTRY_ID | 臨時群組入口頻道 ID |
      | TEMP_VOICE_TRIGGER_CHANNEL_ID | 臨時語音入口頻道 ID |
      | UPDATE_OWNER_ID | 更新管理員 Discord 使用者 ID |
      | FRC_ASK_MODEL | `/ask` 使用的 Gemini 模型；建議值：`gemini-3.5-flash-lite` |
      | FRC_ASK_ENABLED | 是否啟用 `/ask`；建議初次上線值：`false` |
      | FRC_ASK_MAX_USER_HOUR | 每位使用者每小時 `/ask` 上限；建議值：`10` |
      | FRC_ASK_MAX_USER_DAY | 每位使用者每日 `/ask` 上限；建議值：`30` |
      | FRC_ASK_MAX_GLOBAL_MINUTE | Bot 每分鐘 `/ask` 全域上限；建議值：`12`（官方免費額度為 15 RPM，預留 3 次餘裕） |
      | FRC_ASK_MAX_GLOBAL_HOUR | Bot 每小時 `/ask` 全域上限；建議值：`300`（仍須同時遵守每分鐘及每日額度） |
      | FRC_ASK_MAX_GLOBAL_DAY | Bot 每日 `/ask` 全域上限；建議值：`450`（官方免費額度為 500 RPD，預留 50 次餘裕） |
      | FRC_ASK_CACHE_HOURS | `/ask` 問題快取有效時間（小時）；建議值：`24` |
      | FRC_ASK_MAX_CONTEXT_CHUNKS | 每次送至 Gemini 的文件片段數量；建議值：`16` |
      | FRC_ASK_MAX_CONTEXT_CHARS | 每次送至 Gemini 的原文總字元上限；建議值：`30000` |
      | FRC_ASK_MAX_TPM_ESTIMATE | Bot 每分鐘估算輸入／輸出 Token 上限；建議值：`200000`（官方免費額度為 250K TPM，預留 50K） |
      | FRC_ASK_EMBEDDING_ENABLED | 是否啟用 Gemini 語意向量搜尋；建議值：`true` |
      | FRC_ASK_EMBEDDING_MODEL | Gemini Embedding 模型優先清單，可填多個逗號分隔值；建議值：`gemini-embedding-2,gemini-embedding-001` |
      | FRC_ASK_SEMANTIC_MIN_SCORE | 語意相似度最低門檻；建議值：`0.45`（範圍0到1） |
      | FRC_ASK_TIMEOUT_SECONDS | Gemini API 逾時時間（秒）；建議值：`30` |

      上述 `/ask` 相關 GAS 欄位的程式預設為：功能停用、生成模型為 `gemini-3.5-flash-lite`、Embedding 優先清單為 `gemini-embedding-2,gemini-embedding-001`、語意向量搜尋停用、相似度門檻為 `0.45`。可填多個逗號分隔的 Embedding 模型；程式會依順序嘗試，超額或失敗時自動切到下一個。重新啟動後若成功使用另一模型，新的切片向量會依實際模型分開保存。未設定時仍會使用關鍵字與規則檢索。

      請將 `value` 欄設為**純文字**，避免試算表將 Discord ID 當數字轉換。推播面板需將 `NOTIFY_ROLE_ID` 與 `NOTIFY_ROLE_EMOJI_ID` 設為各含四個逗號分隔值的陣列，依表格順序一一對應；表情 ID 依序對應 TU、FB、TBA、BOT 自訂表情。GAS 會動態讀取所有設定列，不會限定設定名稱：任何一列的 `value` 含逗號時，都會拆成 JSON 字串陣列；沒有逗號時則輸出單一字串。例如 `RSS_CHANNEL_ID` 的值 `123,456` 會成為 `{"RSS_CHANNEL_ID":["123","456"]}`。新增變數列後，Bot 程式應透過 `get_gas_config("變數名稱")` 從 GAS JSON 設定讀取，**不得改從 `.env` 或 `os.getenv` 讀取功能所需的 ID／設定**；刪除不再使用的列也不需修改 GAS。
   3. 在 Apps Script 選取 **部署 → 新增部署 → 網頁應用程式**，執行身分選「我」，存取權選「所有人」，部署後複製以 `/exec` 結尾的網址填入 `.env` 的 `GAS_CONFIG_URL`。這是公開端點；任何取得網址的人都能讀取 JSON 中的 Discord ID，請勿在試算表放 Token、密碼或其他機密。

   Bot 每次啟動都會先向 GAS 取得並驗證所有設定列，成功後寫入 `data/gas_config.json` 作為上次成功快取。GAS 暫時無法連線或回傳無效資料時，會沿用有效快取並私訊 `.env` 的 `GAS_BOOTSTRAP_OWNER_ID`；若從未成功取得設定且沒有有效快取，Bot 不會載入功能，並會嘗試用該聯絡 ID 通知後停止。`GAS_BOOTSTRAP_OWNER_ID` 僅供啟動通知；所有功能使用的 Discord ID（包括管理員 `UPDATE_OWNER_ID`）必須從 GAS JSON 設定讀取，不得依賴舊 `.env` ID。身分組通知只提及 `UPDATE_OWNER_ID`，且只有該使用者對通知按下 ✅ 才會標記完成，不需設定管理員身分組 ID。新增欄位可供新功能使用；但目前 Bot 功能仍需要上表中已使用的設定，若刪除仍被功能讀取的欄位，需同步停用或修改該功能。請勿在公開 GAS 試算表中放置 Token、密碼或其他機密。

   `.env` 已加入 Git 忽略清單；請只在本機填入實際憑證與管理員 ID。Bot 僅支援 Python 3.14.8，啟動時會檢查版本。

   `data/` 已加入 `.gitignore`，包含 PostgreSQL 資料與舊資料備份，不會隨原始碼提交。打包或複製資料前請先完整停止 Bot；PostgreSQL 原生資料目錄只能在相容作業系統／架構及相同 PostgreSQL 主要版本間直接搬移，跨平台需用 `pg_dump`／還原。線上託管只有在主機提供持久化磁碟，且支援該平台的 `pgembed` wheel 時才適合此模式；暫存磁碟可能在重新部署時清空資料。

4. 在 Discord Developer Portal 的 Bot 設定中啟用 **Message Content Intent**，並邀請 Bot 加入伺服器。

5. 確認 Python 版本後，使用虛擬環境中的 Python 啟動 Bot：

   ```powershell
   .\.venv\Scripts\python.exe --version
   .\.venv\Scripts\python.exe main.py
   ```

   若顯示 `ModuleNotFoundError: No module named 'discord'`，請依本節第 2 步，以同一個 `.venv\Scripts\python.exe` 安裝 `requirements.txt` 後再啟動。

### 本機核准更新與自動重啟

Bot 每小時會從 `origin` 抓取 `.env` 中 `UPDATE_BRANCH` 指定的分支。發現新提交時，會私訊 `UPDATE_OWNER_ID` 顯示審核卡片；只有按下「確認更新」才會檢查工作目錄、以 fast-forward 方式更新程式並安裝 `requirements.txt`。更新完成後可選擇「立即重啟」、「暫不重啟」或「發布更新通知」；已是最新版本時也可使用 `!update` 開啟相同的操作選項。通知表單支援 Markdown，會以一次性 Webhook 發送至 GAS 的 `NOTIFY_CHANNEL_ID`，並提及 `NOTIFY_ROLE_ID` 第四個身分組；發布通知不會改變 Bot 的重啟狀態。Bot 需要在推播頻道具有「管理 Webhook」權限。管理員須以私訊 Bot `!update` 立即檢查；這不會略過更新核准。拒絕或 15 分鐘內未審核都不會更新。有未提交的本機變更時會中止，不會 stash 或覆寫。

自動更新必須在真正的 Git clone 工作目錄執行；GitHub 的 **Download ZIP／分支壓縮檔不包含 `.git` 資料**，因此 Bot 無法讀取分支、執行 `git fetch` 或更新。ZIP 下載版本仍可手動啟動，但自動更新會停用，私訊 `!update` 會回報此原因。若要使用自動更新，請先停止舊 Bot，從 PowerShell 在要放置專案的目錄執行：

```powershell
git clone --branch feature/approved-local-updates https://github.com/ElvisTang0823/unipards_discord.git unipards_discord
Set-Location .\unipards_discord
```

使用中的更新分支必須同時是本地目前分支及 `.env` 的 `UPDATE_BRANCH`。測試此功能分支時請設定 `UPDATE_BRANCH=feature/approved-local-updates`；功能合併到 `master` 後，若要追蹤正式分支則改為 `UPDATE_BRANCH=master`。從 ZIP 搬到 clone 時，請在舊 Bot 完全停止後，將自己的 `.env` 複製到 clone，並按一般安裝步驟在 clone 重新建立 `.venv`、安裝套件。不要複製舊 `.venv`；若要沿用本機 PostgreSQL 資料，請在 Bot 和 PostgreSQL 都停止後備份並搬移 `data/`，避免覆蓋或遺失現有資料。

要讓 Bot 關閉後自動重新啟動，必須從專案根目錄執行 `run_bot.bat`，並保持該命令視窗開啟：

```powershell
.\run_bot.bat
```

不要直接用 `.\.venv\Scripts\python.exe main.py` 啟動後期待它自行重啟；直接啟動時，Bot 程序結束就會停止，沒有外部程序負責再次啟動。`run_bot.bat` 會使用 `.venv` 中的 Python；每次 Bot 程序結束後，批次檔會顯示「Bot stopped. Restarting in 3 seconds...」，等待 3 秒再啟動。自動更新按鈕關閉 Bot 後，也必須由此批次檔重新啟動。若你是用 Windows 工作排程器開機啟動，請設定它執行專案中的 `run_bot.bat`，而不是直接執行 `main.py` 或 Python。

若關閉日誌沒有出現「PostgreSQL database pool closed」，請確認執行目錄內的 `database.py` 是最新版本；pool 關閉警告是資源清理問題，與批次檔是否負責重啟是不同問題。GitHub ZIP 不支援內建自動拉取；使用 ZIP 時需手動取得新版程式，再由 `run_bot.bat` 啟動。

更新主機須已設定可讓 Git 非互動式存取 `origin` 的憑證。

### 僅啟動投票功能進行測試

在 PowerShell 執行以下指令，只載入 `vote` Cog：

```powershell
$env:BOT_COGS = ""
.\.venv\Scripts\python.exe main.py
```

可用空格或逗號指定多個 Cog，例如 `$env:BOT_COGS = "vote info"`。名稱仍使用 Cog 檔名（不含 `.py`），不需要加上分類資料夾。隔離模式只載入並同步所選 Cog 的全域斜線指令，並移除伺服器中與這些指令同名的伺服器專屬版本。請使用獨立的測試 Bot Token；此模式會更新該 Bot Application 的全域斜線指令，Discord 顯示新指令可能需要一些時間。
若要單獨測試表符報名，請改用 `$env:BOT_COGS = "signup"`。
若要單獨測試揪團，請使用 `$env:BOT_COGS = "order"`。

清除 `BOT_COGS` 設定後再執行 Bot，則會載入所有功能：

```powershell
Remove-Item Env:BOT_COGS
.\.venv\Scripts\python.exe main.py
```

## 目前指令

### FRC `/ask`

- `/ask` 僅使用最新賽季官方 FRC Game Manual PDF 與官方 Team Update 合併 PDF 回答規則問題，不逐篇下載單獨的 Team Update PDF。
- 新年度的兩份來源完成索引後會取代舊年度的啟用來源；舊資料保留於資料庫但不再參與檢索。
- 官方 PDF 以 MarkItDown 逐頁轉成 Markdown，再按頁碼與規則切塊；Markdown 表格會按列分段並在每段重複表頭。切換解析格式時以 `index_version` 建立新索引與向量，兩份來源全部完成後才啟用新版本；失敗時保留舊版供回退，不參與目前檢索。
- 索引會額外依章節產生摘要與獨立向量，只用來導覽到相關章節；`/ask` 仍會取回並引用原始片段及頁碼，摘要不會當作答案證據。摘要與來源片段一同分版本保存；未完成摘要或向量時不會啟用新文件。首次摘要生成每 5 秒最多呼叫一次 Gemini，可能需要數分鐘。
- 摘要首次建立或重建會額外使用 Gemini 生成與 Embedding API；既有來源若摘要內容及模型未變更，後續排程會沿用，不會每天重做。單次 `/ask` 預設最多提供 16 個原文片段、30,000 字元，並可由 `FRC_ASK_MAX_CONTEXT_CHUNKS`、`FRC_ASK_MAX_CONTEXT_CHARS` 調整。
- 首次部署 Markdown 索引版本時會重新下載、解析目前賽季 PDF，並在向量搜尋啟用時重新呼叫 Gemini Embedding；期間可能產生 API 用量。轉換或向量建立失敗不會啟用不完整的新索引。
- 文件向量以每批最多 20 段呼叫 Gemini `batchEmbedContents`，減少網路往返；Embedding 配額仍須依各段輸入文字計算。
- MarkItDown 的表格還原受 PDF 版面及掃描品質影響；目前不啟用 OCR，不能保證每個表格都能正確轉出 Markdown。
- 不使用 FIRST Q&A、中文翻譯或未列為官方來源的網站。
- 詢問指定 Team Update 編號時（例如 `Team Update 12`），會優先搜尋合併 PDF 中該編號的片段。
- 回答以繁體中文精簡摘要為主，不附逐頁引用或信心等級；可根據檢索到的官方片段合理推測，但必須標明「推測：」，不得將推測寫成明確規定，依據不足時簡短說明。
- `/ask` 不負責賽季任務、戰術建議、隊伍判斷、歷年規則比較或未收錄來源的問題。
- `GEMINI_API_KEY` 必須留在 `.env`；模型與配額等功能設定由 GAS 的 `BotConfig` 動態提供，不得放入公開設定或日誌。
- `/ask` 回覆會依固定格式分段，單段約 1,900 字元；來源連結與規則編號不會被切斷。
- FRC `/ask` 可設定個人每小時／每日、全域每分鐘／小時／每日配額及快取時間；官方免費額度建議保留 RPM、RPD與TPM餘裕。

- `!ping`：回覆 Bot 的延遲。
- `/info`：在伺服器任何頻道讀取 `commands.json` 並以私人回覆分頁顯示可用指令，可透過上一頁／下一頁按鈕翻頁。可提供指令名稱（例如 `/info command:/create-vote`）查詢單一指令的用法與說明。
- `/system`：以私人 Embed 顯示「雲豹的窩」、「倉儲系統」與「報帳系統」的連結按鈕。Discord 的直接連結按鈕固定為灰色。
- `/create-channel <頻道類型> [頻道名稱]`：在指定建頻入口建立「私聊群」或「活動討論群」。
- `/create-signup`：建立表符報名活動；建立者自動報名，成員以 ✅ 加入、移除 ✅ 取消，可填寫僅建立者可見的備註，修改時會帶入上次內容。可設定名額上限；超額時由建立者在私訊中挑選錄取者，未於 30 分鐘內完成或無法私訊時依報名順序遞補。截止後直接將原報名卡更新為結果，卡片外提及發起者並顯示「報名「標題」已截止，結果如下：」，並私訊發起者結果公告連結；錄取與候補名單在卡片內提及成員（無候補時不顯示候補卡）；名單每 15 人分頁，卡片按鈕會為每位使用者開啟獨立私人分頁。不限制身分組。活動說明同樣支援實際換行或輸入 `\n`。卡片標題格式為「報名｜{標題}」／「報名結果｜{標題}」，固定使用 `#5765F2`，頁尾統一顯示截止時間與狀態。
- `/create-vote`：建立投票；成員透過私人下拉選單選擇並可覆蓋原選擇，截止後直接編輯原投票卡公布票數與結果，移除投票按鈕，並在同一則訊息提及發起者及私訊發起者結果公告連結。投票卡片會以發起者的伺服器暱稱與 Discord 頭貼發送；投票說明支援多行，實際換行或輸入 `\n` 都會顯示為換行。卡片標題格式為「投票｜{標題}」／「投票結果｜{標題}」，固定使用 `#FAC84B`，頁尾統一顯示截止時間與狀態。
- `/create-order`：建立揪團並設定截止時間；菜單圖片可不填，但必須有圖片或非空白說明文字，否則不會建立。說明可直接輸入文字、多行內容或 `\n` 分行，不強制必須是連結。建立者預設自動加入，也可透過按鈕登記品項。成員按鈕開啟表單，以一行一個品項與價格登記多項；再次提交會覆蓋，空白提交會清除登記。截止後直接編輯原揪團卡，卡片 Embed 說明會接續列出 `<@成員>` 與 `└ 品項` 明細，卡片外提及發起者並顯示「揪團「標題」已截止，結果如下：」，並私訊發起者結果公告連結；每頁最多 15 行（包含成員提及與品項），每位使用者每段最多列 14 個品項，超過時會在下一頁重複提及該使用者，避免將每頁撐超過 15 行。品項文字中的 Markdown 符號會跳脫，避免被當成格式解析。多頁明細可由卡片按鈕各自開啟私人分頁。卡片標題格式為「揪團｜{標題}」／「揪團結果｜{標題}」，固定使用 `#E86060`，頁尾統一顯示截止時間與狀態。
- `!rename <頻道名稱>`：由自動建立頻道的建立者變更頻道名稱；名稱長度需為 1 到 100 個字元。
- `!close`：由建立者將活動討論群移至封存分類；封存後只有原本明確獲准檢視的對象可讀取歷史，且不可發言，Bot 會解除追蹤。臨時群組／個人語音頻道則會刪除。

Bot 會每分鐘檢查 FIRST FRC Community RSS 的最新三則文章，並在頻道 `1555919971002089595` 以一次性 Webhook 發送尚未發布的卡片；Webhook 顯示名稱為「FRCblog推播通知」、頭貼使用 `assets/notify/1.png`，訊息會顯示「FRC部落格更新囉！來看看最新的文章~」並提及身分組 `1555933526665334977`。卡片顯示文章標題、RSS 圖片與原文連結，並以 PostgreSQL 中的 RSS GUID 和文章連結去重。首次啟動會讀取完整頻道歷史並將已發卡片寫入資料庫；完成後每次檢查會核對最近 100 則訊息。歷史讀取逾時或資料庫無法使用時，該輪會略過發送，避免在無法確認去重狀態時重複發卡。卡片顏色為 `#ED1C24`。

Bot 也會每分鐘檢查 FIRST FRC 的 Team Update 頁面，依連結文字辨識 `Team Update {數字}`。第一次檢查會通知最新一筆，並將頁面上已存在的連結記錄到 PostgreSQL；之後每次檢查會依序通知所有新連結。卡片以一次性 Webhook 發送，名稱為「TeamUpdate推播通知」、頭貼使用 `assets/notify/0.png`；標題連結至原始 PDF、顏色為 `#DAB299`，Footer 以該連結作為去重 ID，通知提及 GAS 設定 `NOTIFY_ROLE_ID` 的第一個身分組。

加入指定語音入口頻道（`1556272392458735668`）會自動建立個人語音頻道並將成員移入；頻道空置後會自動刪除。自動建頻的建立者資料存放於 `channel_owners` 資料表。

啟動時會自動載入 `cogs/` 內的 Cog，並在專案內的 PostgreSQL 資料庫建立 `bot_settings`、`channel_owners`、`vote_polls`、`vote_ballots`、`signup_events`、`signup_members`、`order_events`、`order_participants`、`command_rate_limits`、`first_rss_items`、`first_rss_history_scans`、`team_update_items`、`frc_manual_documents`、`frc_manual_chunks`、`frc_manual_ingestions`、`frc_ask_usage` 與 `frc_ask_cache` 資料表。獨立的 FRC `/ask` 資料系統位於 `cogs/frc_manual/`，不是 `cogs/notifies/`；其中 `frc_manual.py` 每24小時探索官方 Season Materials、驗證官方 PDF網域並安全建立 Manual 索引，`retrieval.py` 負責問題正規化、規則優先搜尋及安全上下文組裝。
每位使用者（跨伺服器）的非建立指令共用「任一滾動 1 秒最多 2 次」限流；`/create-channel`、`/create-vote`、`/create-signup`、`/create-order` 共用每小時一次限流，且不另設伺服器活動上限。限制在 PostgreSQL 中原子記錄，可跨 Bot 重啟及多個 Bot 程序生效。資料庫操作使用最多 4 個背景工作者及有界佇列；佇列滿載時會拒絕新資料庫工作，不會無限制累積。此限制只約束指令執行，不限制按鈕、選單、表單、反應事件或到達 Discord／主機的網路流量，也不能取代 Discord 或主機商的 DDoS 防護。
Slash Command 會在啟動時同步至 Discord；新增或修改指令後，請同步更新 `commands.json`。
啟動時會重新同步目前載入的全域斜線指令定義，令 Discord 端與程式保持一致；並移除每個已加入伺服器內與目前全域指令同名的伺服器專屬指令，避免舊版本遮蔽新版。未載入的全域舊指令會由全域同步移除。
Bot 上線後會顯示「正在玩 FRC6998團隊的24小時助理機器人」活動狀態。

建頻功能依賴設定好的 Discord 分類與入口頻道 ID。Bot 需在相關分類／頻道擁有「管理頻道」權限；自動語音頻道另需「移動成員」權限。自動建立頻道的建立者可在 Discord「編輯頻道 → 權限」管理成員與身分組的頻道權限；建立者只有頻道層級「管理權限」，不會取得「管理頻道」權限。Bot 會保護建立者、@everyone 及 Bot 本身的權限覆寫，並禁止其他對象透過頻道覆寫取得「管理頻道」權限。`!rename` 與 `!close` 僅限該頻道建立者使用，執行時由 Bot 進行改名、封存或刪除；前綴指令依賴 Message Content Intent。

`/create-vote` 需要 Bot 在投票頻道具有「管理 Webhook」權限，以投票發起者的伺服器暱稱與 Discord 頭貼建立投票卡，並在截止時編輯原卡公布結果。每個投票會建立專用 Webhook，投票結束後會刪除；Webhook 憑證僅在投票開放期間保存在 PostgreSQL，並於完成後清除。

`/create-signup` 需要 Bot 在活動頻道具有「管理 Webhook」、「檢視頻道」、「傳送訊息」、「嵌入連結」、「新增反應」及「讀取訊息歷史」權限；若在討論串建立活動，也需能在討論串傳送訊息。報名卡片及公告會以建立者的伺服器暱稱與 Discord 頭貼發送。截止時會重新讀取 ✅ 反應以確認最終名單，並在活動結束後清除 Webhook 憑證。報名資料保存在 PostgreSQL 的 `signup_events` 與 `signup_members` 資料表。

`/create-order` 需要 Bot 在揪團頻道具有「管理 Webhook」、「檢視頻道」及「傳送訊息」權限；若在討論串建立，也需能在討論串傳送訊息。菜單圖片可選填，但必須有圖片或非空白說明文字（可多行），未提供兩者時不會建立。截止時會直接編輯原揪團卡：Embed 說明文字先列揪團說明，再接續以 `<@成員>` 和 `└ 品項` 列出明細；一般訊息內容只提及發起者。名單多頁時可從卡片按鈕各自開啟私人分頁。揪團資料保存在 `order_events` 與 `order_participants` 資料表，Webhook 憑證於完成後清除。

`/create-signup` 會直接編輯原報名卡公布結果；卡片內提及錄取與候補成員，卡片外提及發起者。`/create-vote` 會直接編輯原投票卡公布結果 Embed，並在同一則訊息提及發起者。

Bot 啟動時會檢查卡片頻道是否已有帶有專用 footer 的身分組設定卡片；只有找不到時才會發佈。Bot 需要能讀取卡片頻道歷史並發送訊息，也需要能在管理員通知頻道查看及發送訊息。持久化按鈕會在 Bot 重啟後繼續有效。已設定伺服器暱稱的成員無法開啟姓名表單；未設定暱稱的成員提交姓名後，Bot 會嘗試以該姓名設定伺服器暱稱，並通知管理員協助設定身分組。此功能需要 Bot 有「管理暱稱」權限，且 Bot 的角色順位高於該成員。管理員設定身分組後，指定管理員之一對通知按下 ✅，Bot 便會將通知更新為已設定完成。Bot 需具備新增反應與編輯自己訊息的權限。

執行紀錄會同時輸出在終端與 `logs/` 資料夾。每次啟動都會建立新的 `bot_時間戳.log` 檔案；日誌檔不會提交到 Git。
