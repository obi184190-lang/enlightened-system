#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SniperHunter Core - 台股全市場 AI 紀律波段海選

掃描上市櫃所有 4 碼普通股，通過四層漏斗才列入候選：
  A 技術面：低基期（距 52 週高點回檔 20%~45%、站穩季線、點火）+ 股性（ATR、均量、價格帶）
  B 基本面：ROE、自由現金流、PE
  C 籌碼面：近 N 日外資＋投信合計買超（TWSE T86；上櫃股無資料時依設定放行並標註）
  D 綜合評分：低基期折價 + ROE 強度 + 波動 + 量能，取前 5 名供人工拍板 3 檔

所有門檻在 config/swing_filter.json，與 stock_monitor.py 共用 scripts/swing_filter.py。

環境變數：
  SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY  寫入 ai_swing_candidates（選用）
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID      推播（選用）
  ACCOUNT_CAPITAL                            總資金（與 Phase 1 共用），用來算建議張數；本 repo 是公開的，
                                             請放在 GitHub Secrets，不要寫進程式碼
  SNIPER_CODES                               只掃指定代號（逗號分隔），測試用
"""

import html
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import swing_filter  # noqa: E402

TW_TZ = timezone(timedelta(hours=8))

# ==========================================
# 1. 環境變數與資金風控憲法參數 (Phase 1)
# ==========================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# 與 Phase 1 風控憲法共用 Secret ACCOUNT_CAPITAL
TOTAL_CAPITAL = int(os.getenv("ACCOUNT_CAPITAL") or os.getenv("SWING_TOTAL_CAPITAL") or 0)
CORE_POOL_RATIO = 0.70           # 70% 核心波段現股池
MAX_POSITIONS = 3                # 最多 3 檔
PER_STOCK_BUDGET = int(TOTAL_CAPITAL * CORE_POOL_RATIO / MAX_POSITIONS) if TOTAL_CAPITAL else 0
HARD_STOP_LOSS_PCT = -0.08       # 硬停損 -8%
TRAILING_STOP_TRIGGER = 0.15     # 獲利 +15% 啟動移動停利
TRAILING_STOP_DRAWDOWN = 0.07    # 啟動後自高點回檔 7% 出清
TOP_N = 5


# ==========================================
# 2. 取得台股全市場上市櫃代號清單 (TWSE / TPEx)
# ==========================================
def get_all_tw_tickers() -> list:
    """從證交所 ISIN 頁抓所有 4 碼普通股代號（排除 ETF 00xx 與權證）。"""
    only = [c.strip() for c in os.getenv("SNIPER_CODES", "").split(",") if c.strip()]
    tickers = []
    urls = [
        ("https://isin.twse.com.tw/isin/C_public.jsp?strMode=2", ".TW"),   # 上市
        ("https://isin.twse.com.tw/isin/C_public.jsp?strMode=4", ".TWO"),  # 上櫃
    ]
    headers = {"User-Agent": "Mozilla/5.0"}
    for url, suffix in urls:
        try:
            resp = requests.get(url, headers=headers, timeout=30)
            resp.encoding = "big5"
            df = pd.read_html(resp.text)[0]
            for val in df[0].dropna():
                parts = str(val).split("　")
                if len(parts) != 2:
                    continue
                code, name = parts[0].strip(), parts[1].strip()
                if code.isdigit() and len(code) == 4 and not code.startswith("00"):
                    if only and code not in only:
                        continue
                    tickers.append({"code": code, "name": name, "yf_symbol": f"{code}{suffix}"})
        except Exception as e:
            print(f"[警告] 抓取清單失敗 ({suffix}): {e}")
    return tickers


# ==========================================
# 3. 四層漏斗 (Phase 2)
# ==========================================
def analyze_stock(stock_info: dict, cfg: dict, chips: swing_filter.ChipHistory) -> dict:
    """通過全部濾網回傳候選資料，否則回 None。先跑技術面，省下基本面的 API 次數。"""
    symbol = stock_info["yf_symbol"]
    try:
        ticker = yf.Ticker(symbol)

        # --- 層級 A：技術面、流動性與低基期位階 ---
        hist = ticker.history(period="1y").dropna(subset=["Close"])
        if hist.empty or len(hist) < 120:
            return None
        tech = swing_filter.compute_technical_frame(hist, cfg)
        last = tech.iloc[-1]
        if not (last["low_base_ok"] and last["volatility_ok"]):
            return None
        curr_price = float(hist["Close"].iloc[-1])

        # --- 層級 B：基本面 ---
        fundamentals = swing_filter.fetch_fundamentals(ticker)
        # --- 層級 C：籌碼 ---
        chip_series = chips.daily_net(stock_info["code"], cfg["chip"]["investors"])

        result = swing_filter.evaluate(stock_info["code"], hist, cfg, fundamentals, chip_series)
        if not result["passed"]:
            return None

        # --- 紀律執行參數 ---
        if PER_STOCK_BUDGET:
            suggested_shares = int(PER_STOCK_BUDGET // (curr_price * 1000)) * 1000
            if suggested_shares < 1000:
                return None
        else:
            suggested_shares = None

        roe = fundamentals.get("roe") or 0
        drawdown = float(last["drawdown_from_high"])
        atr_pct = float(last["atr_pct"]) * 100
        vol_ratio = float(last["vol_ratio"]) if pd.notna(last["vol_ratio"]) else 0.0
        # 綜合評分 (低基期折價 + ROE 強度 + 波動 + 量能)，權重沿用原版
        score = round(roe * 100 * 0.4 + abs(drawdown * 100) * 0.3 + atr_pct * 2 + vol_ratio * 5, 1)
        chip_total = sum(chip_series) if chip_series is not None else None
        fcf, pe, pb = fundamentals.get("fcf"), fundamentals.get("pe"), fundamentals.get("pb")

        return {
            "scan_date": datetime.now(TW_TZ).strftime("%Y-%m-%d"),
            "code": stock_info["code"],
            "name": stock_info["name"],
            "close_price": round(curr_price, 2),
            "roe_pct": round(roe * 100, 2),
            "fcf_million": round(fcf / 1_000_000, 1) if fcf is not None else None,
            "pe": round(pe, 2) if pe is not None else None,
            "pb": round(pb, 2) if pb is not None else None,
            "drawdown_52w_pct": round(drawdown * 100, 2),
            "atr_pct": round(atr_pct, 2),
            "vol_ratio": round(vol_ratio, 2),
            "chip_net_lots": chip_total,
            "filter_summary": result["summary"],
            "suggested_shares": suggested_shares,
            "est_cost": int(suggested_shares * curr_price) if suggested_shares else None,
            "stop_loss_price": round(curr_price * (1 + HARD_STOP_LOSS_PCT), 2),
            "trailing_trigger_price": round(curr_price * (1 + TRAILING_STOP_TRIGGER), 2),
            "score": score,
        }
    except Exception as e:
        print(f"[略過] {symbol}: {e}")
        return None


# ==========================================
# 4. 寫入 Supabase 與發送 Telegram 戰情推播
# ==========================================
def save_candidates(rows: list):
    try:
        from supabase_publisher import _config, _post
    except ImportError:
        return
    if not rows or not _config():
        return
    try:
        resp = _post("ai_swing_candidates", rows, "resolution=merge-duplicates,return=minimal",
                     on_conflict="scan_date,code")
        if resp.status_code in (200, 201, 204):
            print(f"✅ {len(rows)} 檔已寫入 Supabase ai_swing_candidates")
        else:
            print(f"[Supabase 寫入異常] {resp.status_code} {resp.text[:300]}")
    except Exception as e:
        print(f"[Supabase 寫入異常] {e}")


def send_telegram(text: str):
    print(text)
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=15,
        )
        if resp.status_code != 200:
            print(f"[Telegram 發送失敗] {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[Telegram 錯誤] {e}")


def publish_results(candidates: list, cfg: dict):
    today = datetime.now(TW_TZ).strftime("%Y-%m-%d")
    fc, lb = cfg["fundamental"], cfg["low_base"]
    if not candidates:
        send_telegram(
            f"📊 【AI 紀律波段海選】{today}\n今日全市場無同時符合"
            f"「ROE≥{(fc.get('min_roe') or 0):.0%} + 正FCF + 52週回檔"
            f"{abs(lb.get('max_drawdown_from_high') or 0):.0%}~{abs(lb.get('min_drawdown_from_high') or 0):.0%}"
            f" + ATR≥{(cfg['volatility'].get('min_atr_pct') or 0):.1%} + 法人買超」之標的，維持現金觀望。")
        return

    # 直接排序 dict，避免經過 DataFrame 把 None 變成 NaN、整數變浮點（Supabase 不收 NaN）
    top_list = sorted(candidates, key=lambda r: r["score"], reverse=True)[:TOP_N]
    save_candidates(top_list)

    e = html.escape
    lines = [f"🎯 <b>【AI 紀律波段海選戰報】</b> {today}"]
    if PER_STOCK_BUDGET:
        lines.append(f"💰 分倉預算：每檔上限 ${PER_STOCK_BUDGET:,}（最多 {MAX_POSITIONS} 檔）")
    lines.append("")
    for idx, item in enumerate(top_list, 1):
        chip = f"{item['chip_net_lots']:+,}張" if item["chip_net_lots"] is not None else "無資料"
        block = (
            f"<b>{idx}. {e(item['name'])} ({item['code']})</b> | 現價 {item['close_price']}（評分 {item['score']}）\n"
            f" • 基本面：ROE {item['roe_pct']}% | PE {item['pe']} | FCF {item['fcf_million']}M\n"
            f" • 位階波幅：高點回檔 {item['drawdown_52w_pct']}% | ATR {item['atr_pct']}% | 量比 {item['vol_ratio']}x\n"
            f" • 籌碼：外資+投信近{cfg['chip'].get('lookback_days')}日 {chip}\n"
        )
        if item["suggested_shares"]:
            block += f" • 紀律執行：建議 {item['suggested_shares'] // 1000} 張（約 ${item['est_cost']:,}）\n"
        block += (f" • 停損/停利：硬停損 {item['stop_loss_price']} (-8%) ｜ 移動停利啟動 "
                  f"{item['trailing_trigger_price']} (+15%，之後高點回檔 {TRAILING_STOP_DRAWDOWN:.0%} 出清)\n")
        lines.append(block)
    lines.append("⚠️ <b>風控憲法提醒</b>：嚴禁逆勢當沖摸底；若動用融資，觸及硬停損價無條件市價砍倉。")
    send_telegram("\n".join(lines))


# ==========================================
# 5. 主程式
# ==========================================
def main():
    cfg = swing_filter.load_config()
    print("🚀 開始掃描台股全市場高 ROE + 低基期潛力股...")
    all_stocks = get_all_tw_tickers()
    print(f"📋 共取得 {len(all_stocks)} 檔上市櫃普通股，開始執行四層漏斗過濾...")
    if not all_stocks:
        print("❌ 取不到股票清單")
        sys.exit(1)

    chips = swing_filter.ChipHistory(days=int(cfg["chip"].get("lookback_days") or 5))
    matched = []
    for i, stock in enumerate(all_stocks):
        res = analyze_stock(stock, cfg, chips)
        if res:
            matched.append(res)
            print(f"✨ 命中標的: {res['name']}({res['code']}) - ROE:{res['roe_pct']}%, "
                  f"回檔:{res['drawdown_52w_pct']}%, {res['filter_summary']}")
        if (i + 1) % 50 == 0:  # 避免 Yahoo Finance 限流
            time.sleep(1.5)

    print(f"✅ 掃描完成，共篩出 {len(matched)} 檔符合條件標的。")
    publish_results(matched, cfg)


if __name__ == "__main__":
    main()
