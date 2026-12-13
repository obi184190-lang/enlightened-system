# Capafy Agent 發布與維護說明

本檔記錄 `skills/enlightened-taiwan-stock` 如何發布成 Capafy 付費 Agent，以及之後更新、換金鑰時要注意的事。**本檔不含任何金鑰值。**

最後更新：2026-12-06

## Agent 基本資料

| 項目 | 設定 |
|---|---|
| Agent ID | `3857512583`（之後更新一律沿用，不要另建新 Agent） |
| 狀態 | 2026-12-07 審核通過並上架（v1.0.0）；創作者認證 2026-12-07 通過 |
| 公開連結 | https://capafy.ai/zh-hant/agent/3857512583 |
| 名稱 | 開明體系台股情報分析專家 雙引擎自動化投研情報站 |
| 定價 | 每月訂閱 US$6.6，3 天免費試用，每月 150 次請求 |
| 執行方式 | 執行於 Capafy（run_online），隨需啟動 |
| 執行環境 | Claude Code（`claude-sdk`） |
| 技能 | `enlightened-taiwan-stock`，平台路徑 `.claude/skills/enlightened-taiwan-stock` |
| 主模型 | Haiku 4.5（`claude-haiku-4-5-20251001`），預估執行時間 1 分鐘 |
| 資料分享聲明 | AI 服務提供方 Anthropic；其他第三方 Supabase（僅以股票代號查詢唯讀台股資料） |

## Capafy 上託管的金鑰

在 Capafy 審核頁的「Agent 工作區」設定，值只存在 Capafy，不在本儲存庫。v1.0.1 起分兩種放法：

| 名稱 | 放在哪 | 內容 |
|---|---|---|
| `ANTHROPIC_API_KEY` | 託管 Key（LLM 設定） | Claude Console 的 `capafy-agent` 金鑰，服務網域 `https://api.anthropic.com`，模型 Haiku 4.5 |
| `SUPABASE_URL` | 不需要設定（v1.0.2 起程式內建 `https://ejxemwuxkcqtsubzggxm.supabase.co`） | 設了也只當優先值，連不上會自動改用內建網址 |
| `SUPABASE_ANON_KEY` | 環境變數與通用設定・容器注入 | Supabase 的 **publishable** 金鑰（`sb_publishable_...`） |

Supabase 兩筆**不要**用「新增託管 Key」（URL + Key 組合）：那種方式容器裡只有佔位值，`apikey` 標頭不會被換成真金鑰，Supabase 回 401 Invalid API key（v1.0.0 就是這樣壞的）。publishable 金鑰本來就是公開金鑰，用容器注入即可。

**Capafy 絕對不要放 `sb_secret_` 或 service_role 金鑰。** Agent 只需要唯讀權限。

## Supabase secret 金鑰放在哪裡

| Supabase 金鑰名稱 | 用途 | 存放位置 |
|---|---|---|
| `enlightened_system` | 股票監控寫入 `stock_monitor_signals` | 本儲存庫 Actions secret `SUPABASE_SERVICE_ROLE_KEY` |
| `taiwan_stock_report_v2` | 日報寫入 `daily_macro_reports` | `taiwan-stock-daily-report` 的 Actions secret `SUPABASE_SERVICE_ROLE_KEY` |

Claude Console 的 API 金鑰：日報用 `taiwan-stock-bot`，Capafy Agent 用 `capafy-agent`，兩者共用同一個帳戶餘額。

### 換金鑰的順序

1. 在 Supabase（Project Settings → API Keys）建新的 secret key。
2. 更新所有使用處（GitHub Actions secret）。
3. 手動執行 workflow，確認紀錄出現寫入成功的訊息。
4. 最後才刪除舊金鑰。

## 更新 Agent 的步驟

雲端工作階段結束後，publisher 與登入狀態都會消失，每次更新都要重來：

1. 修改 `skills/enlightened-taiwan-stock` 並推上 GitHub。
2. 依 `https://api.capafy.ai/install-publisher-skill.md` 安裝 capafy-publisher 到 `~/.claude/skills/`。
3. 登入：用 Email 驗證碼（`login-init` → `login-verify`）。驗證碼 5 分鐘內有效，要先同意 Capafy 服務條款與隱私權政策。
4. `publish-init --env claude-sdk --runtime-dir <本儲存庫根目錄> --skill-dir <本儲存庫>/skills/enlightened-taiwan-stock --agent-id 3857512583`，再用 `--selections-file` 送出選擇。
5. 到回傳的網址確認技能，按「確認提交」。
6. `publish-submit --agent-id 3857512583 --action prepare`，再 `--action continue_upload`。
7. 到回傳的審核頁確認金鑰託管，然後提交審核。
8. 用 `publish-remote-status --agent-id 3857512583` 確認平台狀態。

這版 publisher 沒有 `publish-configure` 指令，金鑰託管是在上傳後的審核頁完成。

## 踩過的雷

| 狀況 | 解法 |
|---|---|
| 雲端環境存過無效的 `api.capafy.ai` 網路密鑰，代理會蓋掉登入後的權杖，一直回 401 | 到環境設定刪除該網路密鑰 |
| 審核頁、確認頁是臨時連結，約 1 小時失效，未保存的內容會消失 | 填一段就保存一次；過期用 `publish-refresh-url` 取新連結，不要按「重新上傳套件」 |
| LLM 設定的密鑰值是平台帶入的佔位文字，驗證回 `invalid x-api-key` | 清空後貼上 Claude Console 新建的金鑰（建立時選「其他地方」） |
| `SUPABASE_URL` 留著範例文字 `<專案ID>`，保存時 Internal server error | 填真正的專案網址 |
| 「Agent 工作區」一直紅色 | 資料分享聲明的「AI 服務提供方」是必填 |
| 切到 Codex 執行環境就要 OpenAI 金鑰 | 維持 claude-sdk |
| 金鑰出現在截圖或聊天裡 | 立刻依上面的順序換掉 |
| v1.0.0 上線後查詢回 Supabase 401 Invalid API key | Supabase 改放「容器注入」環境變數（見上），v1.0.1 修正；程式在 401/403 時會附上金鑰類型（不含內容）方便排查 |
| 新增金鑰時瀏覽器自動填入 `https://api.anthropic.com` 和 Anthropic 金鑰 | 每個欄位先 Ctrl+A 清空再填；誤存的卡片用垃圾桶刪掉，「未勾選的密鑰」不要按重新勾選 |
| v1.0.1 的 `SUPABASE_URL` 多打一個 e（`eejx...`），面板改正後執行環境仍讀到舊值 | v1.0.2 把網址寫進程式當預設值；Capafy 只留 `SUPABASE_ANON_KEY` |
| 「版本」分頁一直紅色 | 更新日誌每個語言（繁體中文主要、英文）都要填 |
| 測試執行請 Agent 印出環境變數會被拒絕 | 正常的安全行為，改看程式錯誤訊息裡的金鑰類型 |

## 待辦（2026-12-05）

- [x] 儲值 Anthropic（2026-12-06）：已加值約 US$10，啟用自動儲值（低於 US$5 補回 US$20），每月支出上限 US$50。
- [x] 修 `stock_monitor_signals` 欄位型別（2026-12-06）：線上 `confidence` 原本是 integer，已改成 numeric；Stock Monitor #464 確認「6 檔訊號已 upsert」。線上表另有 `id` 主鍵與 `stock_code` 唯一鍵，`data_date` 為 text。
- [x] RLS 複檢（2026-12-06）：兩張表都已開啟 RLS，各只有一條 `SELECT to public` 政策，沒有 INSERT／UPDATE／DELETE。
- [x] 上傳 v1.0.1（2026-12-08 已送審，自動發佈）：Supabase 改容器注入、資料基準開頭、查無個股引導、中文股名查詢、JWT 才加 Bearer。
- [x] v1.0.1 通過（2026-12-09），但查詢失敗（網址打錯）
- [x] 上傳 v1.0.2（2026-12-09 送審）：內建 Supabase 網址
- [ ] v1.0.2 通過後實測「2330 台積電最新訊號？」，應看到 12/04 或更新的資料與免責聲明。
- [ ] 審核通過後更新歡迎訊息（3 個引導範例）；「關於你」可隨時填。
- [ ] 等創作者認證與 Agent 審核結果（Email 通知）。
- [ ] 上架後用試用期實測：日報重點、個股訊號、BUY 清單；確認回覆附免責聲明。

## 送審新版本的檢查清單（v1.0.3／v1.0.4 學到的）

- **容器注入的 `SUPABASE_ANON_KEY` 不會自動沿用。** v1.0.3 送審時漏掉，新實例全部讀不到資料。每次送審都要在「環境變數與通用設定・容器注入」確認它存在（值以 `sb_pu…` 開頭），提交前截圖確認。
- **模型可能被換掉。** v1.0.4 送審頁的模型預設成 Opus 4.6，要改回 Haiku 4.5（`claude-haiku-4-5-20251001`），推理強度選 Low。
- **密鑰值欄位淺藍色＝Chrome 自動填入**，清空後重貼。
- **既有訂閱者不會自動升級。** 新版通過後，買家要自己按「將此 Agent 升級到 vX」。升級會還原舊實例的檔案，測新版要用創作者「測試執行」＋重置實例。
- 版本說明繁中、英文都要填，選「自動發佈此版本」。
