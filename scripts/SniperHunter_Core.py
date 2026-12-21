#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SniperHunter Core - 台股全市場 AI 紀律波段海選

掃描上市櫃所有 4 碼普通股，通過四層漏斗才列入候選：
  A 技術面：低基期（距 52 週高點回檔 20%~45%、站穩季線、點火）+ 股性（ATR、均量、價格帶）
  B 基本面：ROE、自由現金流、PE
  C 籌碼面：近 N 日外資＋投信合計買超（TWSE T86；上櫃股無資料時依設定放行並標註）
  D 綜合評分：低基期折價 + ROE 強度 + 波動 + 量能，取前 5 名供人工拍板 3 檔

所有門檻在 config/swing_filter.json，與 postmarket_swing_report.py 共用 scripts/swing_filter.py。

環境變數：
  SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY  寫入 ai_swing_candidates（選用）
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID      推播（選用）
  ACCOUNT_CAPITAL                            總資金，覆蓋 risk_rules.yaml 預設（repo 公開，放 Secrets）
  SNIPER_CODES                               只掃指定代號（逗號分隔），測試用
"""

import html
import io
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import risk_rules as rr  # noqa: E402
import swing_filter  # noqa: E402

TW_TZ = timezone(timedelta(hours=8))

# ==========================================
# 1. 環境變數與資金風控憲法參數 (Phase 1)
# ==========================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# 資金與出場參數一律讀 Phase 1 風控憲法 risk_rules.yaml（ACCOUNT_CAPITAL secret 覆蓋總資金），不在這裡寫死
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
            # pandas 3 起 read_html 不再接受 HTML 字串（會當成檔名），要包成 StringIO
            df = pd.read_html(io.StringIO(resp.text))[0]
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
def _score(fundamentals: dict, last) -> float:
    """綜合評分（低基期折價 + ROE 強度 + 波動 + 量能），權重沿用原版；命中與差一點共用。"""
    roe = fundamentals.get("roe") or 0
    drawdown = float(last["drawdown_from_high"]) if pd.notna(last["drawdown_from_high"]) else 0.0
    atr_pct = float(last["atr_pct"]) * 100 if pd.notna(last["atr_pct"]) else 0.0
    vol_ratio = float(last["vol_ratio"]) if pd.notna(last["vol_ratio"]) else 0.0
    return round(roe * 100 * 0.4 + abs(drawdown * 100) * 0.3 + atr_pct * 2 + vol_ratio * 5, 1)


def _near_miss_entry(stock_info: dict, curr_price: float, fundamentals: dict,
                     last, result: dict):
    """恰好差一層時組差一點名單列，否則 None（全過/差兩層/資料缺口都不列）。"""
    failed = swing_filter.near_miss_failed_check(result)
    if failed is None:
        return None
    return {
        "code": stock_info["code"],
        "name": stock_info["name"],
        "close_price": round(curr_price, 2),
        "failed_layer": failed["name"],
        "failed_detail": failed["detail"],
        "filter_summary": result["summary"],
        "score": _score(fundamentals, last),
    }


def _tech_penalty(last, curr_price: float, cfg: dict) -> float:
    """技術面差一層時離門檻多遠（越小越接近），供第二輪補抓基本面的排序上限用。"""
    lb, vol = cfg["low_base"], cfg["volatility"]
    penalty = 0.0
    if not last["low_base_ok"]:
        dd = float(last["drawdown_from_high"]) if pd.notna(last["drawdown_from_high"]) else 0.0
        lo, hi = lb.get("min_drawdown_from_high"), lb.get("max_drawdown_from_high")
        if lo is not None and dd < lo:
            penalty += lo - dd
        if hi is not None and dd > hi:
            penalty += dd - hi
        if pd.notna(last["ma60"]) and curr_price < last["ma60"]:
            penalty += float(last["ma60"]) / curr_price - 1
        ign = lb.get("ignition_min_vol_ratio")
        if ign and pd.notna(last["ma20"]) and curr_price < last["ma20"]:
            vr = float(last["vol_ratio"]) if pd.notna(last["vol_ratio"]) else 0.0
            if vr < ign:
                penalty += (ign - vr) / ign * 0.1
    if not last["volatility_ok"]:
        atr = float(last["atr_pct"]) if pd.notna(last["atr_pct"]) else 0.0
        if vol.get("min_atr_pct") and atr < vol["min_atr_pct"]:
            penalty += (vol["min_atr_pct"] - atr) / vol["min_atr_pct"] * 0.1
        avg_vol = float(last["avg_volume_lots"]) if pd.notna(last["avg_volume_lots"]) else 0.0
        if vol.get("min_avg_volume_lots") and avg_vol < vol["min_avg_volume_lots"]:
            penalty += (vol["min_avg_volume_lots"] - avg_vol) / vol["min_avg_volume_lots"] * 0.1
        if vol.get("min_price") and curr_price < vol["min_price"]:
            penalty += (vol["min_price"] - curr_price) / vol["min_price"]
        if vol.get("max_price") and curr_price > vol["max_price"]:
            penalty += (curr_price - vol["max_price"]) / vol["max_price"]
    return penalty


def analyze_stock(stock_info: dict, cfg: dict, chips: swing_filter.ChipHistory,
                  rules: "rr.RiskRules", near_misses: list = None,
                  near_miss_candidates: list = None) -> dict:
    """通過全部濾網回傳候選資料，否則回 None。先跑技術面，省下基本面的 API 次數。

    near_misses：傳入 list 時，技術面全過但恰好差一層（基本面/籌碼）的股票
    會被 append 進去（差一點名單，不影響命中與寫入）。
    near_miss_candidates：技術面恰好差一層的股票先記下（附接近程度），
    由呼叫端在命中掃完後第二輪補抓基本面確認，避免拖慢/限流命中掃描。
    """
    symbol = stock_info["yf_symbol"]
    try:
        ticker = yf.Ticker(symbol)

        # --- 層級 A：技術面、流動性與低基期位階 ---
        hist = ticker.history(period="1y").dropna(subset=["Close"])
        if hist.empty or len(hist) < 120:
            return None
        tech = swing_filter.compute_technical_frame(hist, cfg)
        last = tech.iloc[-1]
        curr_price = float(hist["Close"].iloc[-1])
        if not (last["low_base_ok"] and last["volatility_ok"]):
            # 技術面恰好差一層：先記候選，第二輪再補基本面/籌碼確認是否只差這一層
            if near_miss_candidates is not None and bool(last["low_base_ok"]) != bool(last["volatility_ok"]):
                near_miss_candidates.append({
                    "stock_info": stock_info,
                    "penalty": _tech_penalty(last, curr_price, cfg),
                })
            return None

        # --- 層級 B：基本面 ---
        fundamentals = swing_filter.fetch_fundamentals(ticker)
        # --- 層級 C：籌碼 ---
        chip_series = chips.daily_net(stock_info["code"], cfg["chip"]["investors"])

        result = swing_filter.evaluate(stock_info["code"], hist, cfg, fundamentals, chip_series)
        if not result["passed"]:
            if near_misses is not None:
                entry = _near_miss_entry(stock_info, curr_price, fundamentals, last, result)
                if entry:
                    near_misses.append(entry)
            return None

        # --- 紀律執行參數 ---
        suggested_shares = rules.suggested_shares(curr_price)
        if suggested_shares < rules.lot_size:  # 每檔預算連一張都買不起
            return None

        roe = fundamentals.get("roe") or 0
        drawdown = float(last["drawdown_from_high"])
        atr_pct = float(last["atr_pct"]) * 100
        vol_ratio = float(last["vol_ratio"]) if pd.notna(last["vol_ratio"]) else 0.0
        score = _score(fundamentals, last)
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
            "est_cost": int(suggested_shares * curr_price),
            "stop_loss_price": rules.stop_loss_price(curr_price),
            "trailing_trigger_price": rules.trailing_trigger_price(curr_price),
            "score": score,
        }
    except Exception as e:
        print(f"[略過] {symbol}: {e}")
        return None


def evaluate_near_miss_candidate(stock_info: dict, cfg: dict,
                                 chips: swing_filter.ChipHistory):
    """第二輪：技術面恰好差一層的候選，補抓基本面/籌碼後確認是否只差這一層。

    回傳差一點名單列或 None。不做買得起/條件單判斷，純資訊。
    """
    symbol = stock_info["yf_symbol"]
    try:
        ticker = yf.Ticker(symbol)
        hist = ticker.history(period="1y").dropna(subset=["Close"])
        if hist.empty or len(hist) < 120:
            return None
        tech = swing_filter.compute_technical_frame(hist, cfg)
        last = tech.iloc[-1]
        if bool(last["low_base_ok"]) == bool(last["volatility_ok"]):
            return None  # 全過（不該出現在候選）或差兩層
        curr_price = float(hist["Close"].iloc[-1])
        fundamentals = swing_filter.fetch_fundamentals(ticker)
        chip_series = chips.daily_net(stock_info["code"], cfg["chip"]["investors"])
        result = swing_filter.evaluate(stock_info["code"], hist, cfg, fundamentals, chip_series)
        if result["passed"]:
            return None
        return _near_miss_entry(stock_info, curr_price, fundamentals, last, result)
    except Exception as e:
        print(f"[略過差一點候選] {symbol}: {e}")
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


def publish_results(candidates: list, cfg: dict, rules: "rr.RiskRules"):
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
    lines.append(f"💰 分倉預算：每檔上限 ${rules.per_position_budget:,}（最多 {rules.max_positions} 檔）")
    lines.append("")
    for idx, item in enumerate(top_list, 1):
        chip = f"{item['chip_net_lots']:+,}張" if item["chip_net_lots"] is not None else "無資料"
        block = (
            f"<b>{idx}. {e(item['name'])} ({item['code']})</b> | 現價 {item['close_price']}（評分 {item['score']}）\n"
            f" • 基本面：ROE {item['roe_pct']}% | PE {item['pe']} | FCF {item['fcf_million']}M\n"
            f" • 位階波幅：高點回檔 {item['drawdown_52w_pct']}% | ATR {item['atr_pct']}% | 量比 {item['vol_ratio']}x\n"
            f" • 籌碼：外資+投信近{cfg['chip'].get('lookback_days')}日 {chip}\n"
        )
        block += f" • 紀律執行：建議 {item['suggested_shares'] // rules.lot_size} 張（約 ${item['est_cost']:,}）\n"
        block += (f" • 停損/停利：硬停損 {item['stop_loss_price']} ({rules.hard_stop_loss_pct:+.0%}) ｜ 移動停利啟動 "
                  f"{item['trailing_trigger_price']} (+{rules.trailing_trigger_pct:.0%}，"
                  f"之後高點回檔 {rules.trailing_drawdown_pct:.0%} 出清)\n")
        lines.append(block)
    lines.append("⚠️ <b>風控憲法提醒</b>：嚴禁逆勢當沖摸底；若動用融資，觸及硬停損價無條件市價砍倉。")
    send_telegram("\n".join(lines))


# ==========================================
# 5. 主程式
# ==========================================
def main():
    cfg = swing_filter.load_config()
    rules = rr.load_rules()  # 違反風控憲法會直接丟例外，寧可不推播
    print("🚀 開始掃描台股全市場高 ROE + 低基期潛力股...")
    all_stocks = get_all_tw_tickers()
    print(f"📋 共取得 {len(all_stocks)} 檔上市櫃普通股，開始執行四層漏斗過濾...")
    if not all_stocks:
        print("❌ 取不到股票清單")
        sys.exit(1)

    chips = swing_filter.ChipHistory(days=int(cfg["chip"].get("lookback_days") or 5))
    matched = []
    for i, stock in enumerate(all_stocks):
        res = analyze_stock(stock, cfg, chips, rules)
        if res:
            matched.append(res)
            print(f"✨ 命中標的: {res['name']}({res['code']}) - ROE:{res['roe_pct']}%, "
                  f"回檔:{res['drawdown_52w_pct']}%, {res['filter_summary']}")
        if (i + 1) % 50 == 0:  # 避免 Yahoo Finance 限流
            time.sleep(1.5)

    print(f"✅ 掃描完成，共篩出 {len(matched)} 檔符合條件標的。")
    publish_results(matched, cfg, rules)


if __name__ == "__main__":
    main()
