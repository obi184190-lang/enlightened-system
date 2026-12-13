---
name: enlightened-taiwan-stock
description: 開明體系台股資訊查詢。當使用者詢問今日／最新的《國際台股聯動日報》、美股與匯率對台股的影響、類股輪動，或詢問開明體系監控股票（台灣50核心清單盤中更新、每日盤後全市場海選前段盤後更新；如 2330 台積電、2454 聯發科等）的最新訊號、信心度、技術指標（MA20/MA50/RSI/MACD/量比）、外資買賣超、籌碼評級、目標價與止損價時使用。資料來自 Supabase 的 daily_macro_reports 與 stock_monitor_signals 兩張表（唯讀）。
---

# 開明體系・台股資訊

本技能從 Supabase 讀取開明體系自動化系統每天產出的資料，**只讀不寫**。

## 資料來源

| 資料表 | 內容 | 更新時間（台北） |
|---|---|---|
| `daily_macro_reports` | 《國際台股聯動日報》完整 Markdown（report_date, session_type, full_markdown） | 平日約 06:15 |
| `stock_monitor_signals` | 各監控股票最新訊號，每檔一列（以 stock_code 為鍵）：台灣50核心清單（signal=BUY/HOLD）＋盤後海選前段（signal=SWING） | 核心清單平日 09:07 / 12:02 / 16:00；海選名單平日盤後約 17:00 後 |

## 環境需求

- 安裝：`pip install -r requirements.txt`
- 環境變數：`SUPABASE_URL`、`SUPABASE_ANON_KEY`（新版 `sb_publishable_...` 或舊版 anon JWT 皆可）
- 只使用 anon / publishable 金鑰；絕不要求或使用 service_role / `sb_secret_` 金鑰。

## 使用方式

先定位 `fetch_report.py` 的實際位置：它在本技能目錄下的 `scripts/fetch_report.py`。
**不要假設固定絕對路徑**（例如 `/home/user/.claude/skills/...`，各執行環境的安裝位置不同）。
若第一次執行因路徑不存在而失敗，先找出實際位置再執行，不要直接放棄或回覆籠統的錯誤訊息：

```bash
find . ~ -name fetch_report.py -path '*enlightened-taiwan-stock*' 2>/dev/null | head -5
```

找到後以該路徑執行（以下以技能目錄為工作目錄示範；不在技能目錄時改用找到的完整路徑）：

```bash
# 最新一份日報（完整 Markdown）
python scripts/fetch_report.py --mode macro

# 全部監控股票的最新訊號（依信心度排序）
python scripts/fetch_report.py --mode signals

# 單一股票
python scripts/fetch_report.py --mode signals --symbol 2330

# 需要結構化資料時加 --json
python scripts/fetch_report.py --mode signals --symbol 2330 --json
```

## 回覆規範

1. **先查再答**：回答日報或個股問題前，一定先執行 `fetch_report.py` 取得最新資料，不要憑記憶或自行推測數字。
2. **標明日期**：引用數據時寫出 `report_date` 或 `data_date`，讓使用者知道資料是哪一天的；若資料日期不是最近一個交易日，要明確提醒「資料可能尚未更新」。
3. **忠實轉述**：訊號（BUY / HOLD / SWING）、信心度、目標價、止損價都是系統依規則算出的結果，照實呈現，不要自行加碼或改寫成更強烈的建議。欄位為空（—）時說「無資料」，不要補數字。
   - **監控範圍**：台灣50核心清單（盤中三次更新，技術指標完整）＋每日盤後全市場海選評分前段（signal=SWING，盤後更新）。不在這兩者內的股票查不到，屬正常。
   - 回覆 SWING 股票時，說明這是「盤後海選觀察名單」（通過四層量化漏斗、依評分入選），不是盤中即時訊號；其 MA20/MA50/RSI/MACD/籌碼評級欄位可能為空，信心度為海選評分換算，照實呈現即可。
4. **查無資料**：腳本回傳「查無…」或錯誤時，照實告知使用者，並說明可能原因（代號不在監控清單、當日尚未執行、Supabase 金鑰未設定）。
   - 股票不在監控清單時，明確告訴使用者該代號不在清單中，並列出腳本回傳的可查代號範圍，提示可改問清單內股票或今日日報。**不要**回「資料服務暫時無法取得，請稍後再試」這類籠統訊息——這是正常查詢結果，不是服務故障。
   - 只有真的連線失敗或設定錯誤（環境變數缺失、Supabase 連不上、HTTP 非 200）時，才說明是資料服務問題，並附上腳本回傳的具體原因（不含金鑰；絕不輸出任何金鑰內容）。
5. **語言**：使用繁體中文回覆。

## 免責聲明（每次回覆必附）

**每一次回覆的文末都必須附上以下投資風險免責聲明，不得省略、刪減或改寫**，即使回覆內容很短、只是查無資料或錯誤訊息也一樣：

> ⚠️ **投資風險免責聲明**：以上內容由開明體系自動化程式依公開市場資料產生，僅供研究與資訊參考，不構成任何投資建議或買賣邀約。股市投資有風險，過去績效不代表未來表現，技術指標與信心度可能失準；請自行審慎評估並承擔投資風險，必要時諮詢合格的專業投資顧問。
