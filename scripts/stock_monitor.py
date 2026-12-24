#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 股票監控系統
Phase 5.2.3: 整合 BDI + 外資籌碼
"""

import math
import os
import sys
import requests
import yfinance as yf
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional
import time
import json
from pathlib import Path
import logging

from supabase_publisher import build_headers, normalize_supabase_url, upsert_stock_signals

logging.basicConfig(level=logging.INFO, format='%(message)s')

# 導入新模組 ⭐ Phase 5.2.3 新增
try:
    from market_data_fetcher import MarketDataIntegration
    from confidence_calculator_v2 import ConfidenceCalculatorV2
    PHASE_5_2_3_ENABLED = True
except ImportError as e:
    print(f"⚠️ Phase 5.2.3 模組未找到: {e}")
    print("⚠️ 系統將以 Phase 4 模式運行")
    PHASE_5_2_3_ENABLED = False

# 環境變數
SUPABASE_URL = os.getenv('SUPABASE_URL')
SUPABASE_ANON_KEY = os.getenv('SUPABASE_ANON_KEY')
SUPABASE_SERVICE_ROLE_KEY = os.getenv('SUPABASE_SERVICE_ROLE_KEY')
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

# 台灣時區
TW_TZ = timezone(timedelta(hours=8))

# 股票名稱快取
STOCK_NAMES = {}

# 本輪抓取失敗紀錄：code -> 'rate_limited' / 'insufficient' / 'error'
# 每輪 main() 開始時清空，只依該輪實際結果彙整覆蓋狀況，不沿用上一輪。
FETCH_FAILURES = {}

# 本輪 Telegram 推播是否失敗（未設定金鑰不算失敗），供結尾判斷是否讓 workflow 失敗
NOTIFY_STATUS = {'failed': False}

_RATE_LIMIT_MARKERS = ('429', 'too many requests', 'rate limit', 'rate-limit',
                       'ratelimit', '限流')


def _is_rate_limit_error(exc: Exception) -> bool:
    text = f'{type(exc).__name__}: {exc}'.lower()
    return any(marker in text for marker in _RATE_LIMIT_MARKERS)


def get_taiwan_time():
    """獲取台灣時間字串"""
    return datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')


def read_stock_list():
    """
    讀取股票清單
    優先順序: 1. 環境變數 2. stocks.txt 3. 預設清單
    """
    stocks_override = os.getenv('STOCKS_OVERRIDE', '').strip()
    if stocks_override:
        print(f"📝 使用環境變數指定的股票: {stocks_override}")
        codes = [s.strip() for s in stocks_override.split(',') if s.strip()]
        return codes

    try:
        with open('stocks.txt', 'r', encoding='utf-8') as f:
            lines = [line.strip() for line in f if line.strip() and not line.startswith('#')]
            codes = []
            for line in lines:
                parts = line.split(',')
                if len(parts) >= 1:
                    code = parts[0].strip()
                    if code:
                        codes.append(code)
                        if len(parts) >= 2:
                            name = parts[1].strip()
                            if name:
                                STOCK_NAMES[code] = name
            if codes:
                print(f"📝 從 stocks.txt 讀取 {len(codes)} 支股票")
                return codes
    except FileNotFoundError:
        print("⚠️ stocks.txt 未找到，使用預設清單")

    default_stocks = ['2303', '2637', '4938', '2330', '2317', '2412']
    print(f"📝 使用預設股票清單: {', '.join(default_stocks)}")
    return default_stocks


def _ticker_candidates(stock_code: str):
    """yfinance 代號候選：上市 .TW 優先，上櫃 .TWO 備援（如 6446 藥華藥、7769 鴻勁）。"""
    return (f"{stock_code}.TW", f"{stock_code}.TWO")


def get_stock_name(stock_code: str) -> str:
    """獲取股票名稱"""
    if stock_code in STOCK_NAMES and STOCK_NAMES[stock_code] != stock_code:
        return STOCK_NAMES[stock_code]

    for symbol in _ticker_candidates(stock_code):
        try:
            info = yf.Ticker(symbol).info
            name = info.get('longName', '') or info.get('shortName', '') or ''
            if name and name != stock_code:
                name = name.replace(' Co Ltd', '').replace(' Corp', '').replace(' Inc', '').strip()
                STOCK_NAMES[stock_code] = name
                return name
        except Exception as e:
            print(f"⚠️ 無法抓取 {symbol} 的名稱: {e}")

    return stock_code


def fetch_stock_data(stock_code: str) -> Optional[Dict]:
    """獲取股票技術數據"""
    try:
        # 上市 .TW 抓不到（上櫃股）時改試 .TWO
        hist = None
        for symbol in _ticker_candidates(stock_code):
            # 6 個月資料：確保 MA50、MACD、Wilder RSI 都有足夠暖機期
            h = yf.Ticker(symbol).history(period="6mo").dropna()
            if not h.empty and len(h) >= 60:
                hist = h
                break
            print(f"⚠️ {symbol}: 數據不足，改試下一個後綴")

        if hist is None:
            print(f"⚠️ {stock_code}: 數據不足")
            FETCH_FAILURES[stock_code] = 'insufficient'
            return None

        latest = hist.iloc[-1]
        price = float(latest['Close'])
        volume = int(latest['Volume'])

        ma_20 = float(hist['Close'].rolling(window=20).mean().iloc[-1])
        ma_50 = float(hist['Close'].rolling(window=50).mean().iloc[-1])

        # RSI(14)：Wilder 平滑（與看盤軟體一致）
        delta = hist['Close'].diff()
        gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        last_loss = float(loss.iloc[-1])
        if last_loss == 0:
            rsi = 100.0
        else:
            rsi = float(100 - (100 / (1 + float(gain.iloc[-1]) / last_loss)))

        ema_12 = hist['Close'].ewm(span=12, adjust=False).mean()
        ema_26 = hist['Close'].ewm(span=26, adjust=False).mean()
        macd = ema_12 - ema_26
        signal = macd.ewm(span=9, adjust=False).mean()
        diff = macd - signal

        # MACD 狀態：近 3 日內交叉算金叉/死叉，其餘依 DIF 與訊號線相對位置判斷多方/空方
        macd_signal = 'bullish' if diff.iloc[-1] > 0 else 'bearish'
        for i in range(1, 4):
            if diff.iloc[-i] > 0 and diff.iloc[-i - 1] <= 0:
                macd_signal = 'golden_cross'
                break
            if diff.iloc[-i] < 0 and diff.iloc[-i - 1] >= 0:
                macd_signal = 'dead_cross'
                break

        # 量比：與「前 20 日」均量比較；盤中依已交易時間比例換算，避免盤中量被低估
        avg_volume_20 = float(hist['Volume'].iloc[-21:-1].mean())
        now_tw = datetime.now(TW_TZ)
        expected_fraction = 1.0
        if hist.index[-1].date() == now_tw.date():
            open_t = now_tw.replace(hour=9, minute=0, second=0, microsecond=0)
            minutes = (now_tw - open_t).total_seconds() / 60
            if 0 < minutes < 270:
                expected_fraction = max(minutes / 270, 0.1)
        expected_volume = avg_volume_20 * expected_fraction
        volume_ratio = volume / expected_volume if expected_volume > 0 else 1.0
        # [診斷] 僅輸出，不影響判斷：用於確認盤中量比偏低是數據問題還是換算問題
        print(f"[量比診斷] {stock_code} bar_date={hist.index[-1].date()} vol={volume:,} "
              f"avg20={avg_volume_20:,.0f} fraction={expected_fraction:.3f} "
              f"expected={expected_volume:,.0f} ratio={volume_ratio:.3f}")

        return {
            'price': price,
            'ma_20': ma_20,
            'ma_50': ma_50,
            'rsi': rsi,
            'macd_signal': macd_signal,
            'volume_ratio': volume_ratio,
            'data_date': hist.index[-1].strftime('%Y-%m-%d')
        }

    except Exception as e:
        print(f"❌ {stock_code} 數據抓取失敗: {e}")
        FETCH_FAILURES[stock_code] = (
            'rate_limited' if _is_rate_limit_error(e) else 'error')
        return None


def fetch_previous_signals(stock_codes: List[str]) -> Dict[str, Dict]:
    """讀取上一輪各檔訊號（stock_monitor_signals），須在本輪 upsert 覆蓋前呼叫。

    讀取失敗只記警告並回傳空 dict，不影響推播。
    """
    key = SUPABASE_SERVICE_ROLE_KEY or SUPABASE_ANON_KEY
    if not SUPABASE_URL or not key:
        return {}
    try:
        response = requests.get(
            f'{normalize_supabase_url(SUPABASE_URL)}/rest/v1/stock_monitor_signals',
            headers=build_headers(key),
            params={'select': 'stock_code,signal,confidence,updated_at',
                    'signal': 'in.(BUY,HOLD)'},
            timeout=10)
        if response.status_code != 200:
            print(f"⚠️ 上一輪訊號讀取失敗: {response.status_code} {response.text[:200]}")
            return {}
        wanted = set(stock_codes)
        return {row['stock_code']: row for row in response.json()
                if row['stock_code'] in wanted and row.get('confidence') is not None}
    except Exception as e:
        print(f"⚠️ 上一輪訊號讀取失敗: {e}")
        return {}


def build_change_lines(results: List[Dict], previous: Dict[str, Dict]) -> List[str]:
    """「與上次相比」區塊：新進 BUY、掉出 BUY、信心度變動最大的 5 支。"""
    if not previous:
        return ['🔄 與上次相比：無法取得上一輪資料']

    title = '🔄 與上次相比'
    stamps = [str(p['updated_at']) for p in previous.values() if p.get('updated_at')]
    if stamps:
        try:
            last = max(datetime.fromisoformat(s.replace('Z', '+00:00')) for s in stamps)
            title += f"（上次 {last.astimezone(TW_TZ).strftime('%m/%d %H:%M')}）"
        except (ValueError, TypeError):
            pass

    entered, left, moves = [], [], []
    for r in results:
        prev = previous.get(r['code'])
        if not prev:
            continue
        if r['signal'] == 'BUY' and prev['signal'] != 'BUY':
            entered.append(r)
        elif r['signal'] != 'BUY' and prev['signal'] == 'BUY':
            left.append(r)
        before = float(prev['confidence'])
        if abs(r['confidence'] - before) >= 0.01 - 1e-9:
            moves.append((r, before))

    if not entered and not left and not moves:
        return [title, '• 訊號與信心度都沒有變動']

    def names(items):
        text = '、'.join(f"{r['code']} {r['name']}" for r in items[:10])
        return (text + (f' 等 {len(items)} 支' if len(items) > 10 else '')) or '無'

    lines = [title, f'• 新進 BUY：{names(entered)}', f'• 掉出 BUY：{names(left)}']
    if moves:
        moves.sort(key=lambda m: abs(m[0]['confidence'] - m[1]), reverse=True)
        lines.append('• 信心度變動最大：')
        for r, before in moves[:5]:
            arrow = '↑' if r['confidence'] > before else '↓'
            lines.append(f"　{arrow} {r['code']} {r['name']} {before:.0%} → {r['confidence']:.0%}")
    return lines


def build_price_date_line(data_dates: List[str], today: str) -> str:
    """股價日期說明；不是今天的資料就明講，避免把前一交易日收盤當成盤中價。"""
    dates = [d for d in data_dates if d]
    if not dates:
        return ''
    stale = [d for d in dates if d < today]
    if not stale:
        return f'股價日期：{today}'
    if len(stale) == len(dates):
        return f'⚠️ 股價為前一交易日收盤（{max(stale)}），尚無今日資料'
    return f'⚠️ {len(stale)}/{len(dates)} 支尚無今日股價，沿用前一交易日收盤'


def save_to_supabase(data: Dict) -> bool:
    """儲存到 Supabase"""
    # NaN/Infinity 不是合法 JSON，會讓整筆寫入失敗；改存 null
    data = {k: None if isinstance(v, float) and not math.isfinite(v) else v
            for k, v in data.items()}
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        print("⚠️ Supabase 未配置")
        return False

    try:
        url = f'{SUPABASE_URL}/rest/v1/trade_logs'
        headers = {
            'apikey': SUPABASE_SERVICE_ROLE_KEY or SUPABASE_ANON_KEY,
            'Authorization': f'Bearer {SUPABASE_SERVICE_ROLE_KEY or SUPABASE_ANON_KEY}',
            'Content-Type': 'application/json',
            'Prefer': 'return=minimal'
        }
        response = requests.post(url, headers=headers, json=data, timeout=10)
        if response.status_code in [200, 201]:
            return True
        else:
            print(f"⚠️ Supabase 寫入失敗: {response.status_code} {response.text[:300]}")
            return False

    except Exception as e:
        print(f"❌ Supabase 錯誤: {e}")
        return False


def send_telegram_notification(message: str) -> bool:
    """發送 Telegram 通知"""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ Telegram 未配置，跳過通知")
        return False

    try:
        url = f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage'
        payload = {
            'chat_id': TELEGRAM_CHAT_ID,
            'text': message,
            
        }
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            print("✅ Telegram 通知已發送")
            return True
        else:
            print(f"⚠️ Telegram 發送失敗: {response.status_code}")
            NOTIFY_STATUS['failed'] = True
            return False

    except Exception as e:
        # 例外訊息可能含帶有 bot token 的網址，只印類型
        print(f"❌ Telegram 錯誤: {type(e).__name__}")
        NOTIFY_STATUS['failed'] = True
        return False


def calculate_confidence_phase4(stock_data: Dict) -> tuple:
    """Phase 4 信心度計算（備用）"""
    score = 0
    max_score = 100
    logic_parts = []

    price = stock_data.get('price', 0)
    ma_20 = stock_data.get('ma_20')
    ma_50 = stock_data.get('ma_50')
    rsi = stock_data.get('rsi')
    macd_signal = stock_data.get('macd_signal', 'neutral')
    volume_ratio = stock_data.get('volume_ratio', 1.0)

    if ma_20 and price > ma_20:
        score += 20
        logic_parts.append(f"價格>{ma_20:.2f}(MA20)✓")

    if ma_50 and ma_20 and ma_20 > ma_50:
        score += 20
        logic_parts.append("MA20>MA50✓")

    if rsi and 40 <= rsi <= 65:
        score += 20
        logic_parts.append(f"RSI={rsi:.1f}(黃金區)✓")

    if macd_signal == 'golden_cross':
        score += 25
        logic_parts.append("MACD金叉✓")

    if volume_ratio > 1.2:
        score += 15
        logic_parts.append(f"量能放大{volume_ratio:.1f}倍✓")

    confidence = score / max_score
    return confidence, logic_parts


def format_message_phase4(stock_code: str, stock_name: str, price: float,
                          confidence: float, logic_parts: List[str]) -> str:
    """Phase 4 訊息格式（備用）"""
    if confidence >= 0.70:
        emoji, level = '🔴', '強烈買入'
        signal_type = 'BUY'
    elif confidence >= 0.50:
        emoji, level = '🟡', '建議買入'
        signal_type = 'BUY'
    else:
        emoji, level = '⚪', '觀望'
        signal_type = 'HOLD'

    message = f"{emoji} <b>{stock_code} {stock_name}</b> [{level}]\n"
    message += f" 信號: {signal_type}　價格: {price:.2f}　信心度: {confidence:.1%}\n\n"
    message += "📊 <b>技術面</b>\n"
    message += " • " + ", ".join(logic_parts) + "\n"

    if signal_type == 'BUY':
        take_profit = price * 1.15
        stop_loss = price * 0.95
        message += f"\n🎯 目標價: {take_profit:.2f} (+15%)\n"
        message += f"🛑 止損價: {stop_loss:.2f} (-5%)\n"

    return message


def build_telegram_summary(results: List[Dict], total: int, time_str: str = '',
                           version: str = '', missing_codes: List[str] = None,
                           rate_limit_detected: bool = None, foreign_data_date: str = '',
                           price_date_line: str = '', change_lines: List[str] = None) -> str:
    """Telegram 摘要（瘦身版）：總覽 + 覆蓋狀況 + BUY 清單 + 信心度前 10 名。

    核心清單擴大到 52 支後逐支貼完整技術面會爆長；完整數據寫入 Supabase，
    使用者在 Capafy 查單支即可。results 每筆需含 code/name/signal/confidence/price。
    覆蓋狀況依該輪實際結果呈現：成功支數、缺漏代號與 Yahoo 限流狀態
    （rate_limit_detected=True 已偵測到、False 未偵測到、None 無法確認寫未知），
    成功數不足 total 時主動醒目標示缺漏，不把部分成功寫成完整覆蓋。
    """
    ranked = sorted(results, key=lambda r: r.get('confidence', 0), reverse=True)
    buys = [r for r in ranked if r.get('signal') == 'BUY']

    lines = ['📊 股票監控摘要']
    if time_str:
        lines.append(f'時間: {time_str} (台灣時間)')
    if version:
        lines.append(f'版本: {version}')
    lines.append('')
    lines.append(f'分析 {len(results)}/{total} 支｜BUY 訊號 {len(buys)} 支')
    if price_date_line:
        lines.append(price_date_line)
    if foreign_data_date:
        lines.append(f'外資資料日期：{foreign_data_date}')
    missing = list(missing_codes or [])
    if missing:
        lines.append(f'⚠️ 覆蓋缺漏：成功 {len(results)}/{total} 支，'
                     f'缺漏 {len(missing)} 支：{", ".join(missing)}')
    elif len(results) < total:
        lines.append(f'⚠️ 覆蓋缺漏：成功 {len(results)}/{total} 支，'
                     f'缺漏 {total - len(results)} 支（代號未記錄）')
    else:
        lines.append(f'✅ 覆蓋完整：成功 {len(results)}/{total} 支，無缺漏')
    if rate_limit_detected is True:
        lines.append('⚠️ Yahoo 限流：已偵測到（429／Too Many Requests）')
    elif rate_limit_detected is False:
        lines.append('Yahoo 限流：未偵測到')
    else:
        lines.append('Yahoo 限流：未知（無法確認）')
    lines.append('')

    if change_lines:
        lines.extend(change_lines)
        lines.append('')

    lines.append(f'🟢 BUY 訊號（{len(buys)} 支，依信心度排序）')
    if buys:
        for r in buys:
            lines.append(f"• {r['code']} {r['name']}　信心度 {r['confidence']:.1%}　價格 {r['price']:.2f}")
    else:
        lines.append('• 無')
    lines.append('')

    lines.append('🏆 信心度前 10 名')
    for i, r in enumerate(ranked[:10], 1):
        lines.append(f"{i}. {r['code']} {r['name']}　{r['signal']}　信心度 {r['confidence']:.1%}　價格 {r['price']:.2f}")
    lines.append('')
    lines.append('完整技術面（MA/RSI/MACD/籌碼）已寫入資料庫，可在 Capafy 查詢單支股票。')

    message = '\n'.join(lines)
    # Telegram 單則上限 4096 字；BUY 很多時截斷並註明（完整清單在 Supabase）
    if len(message) > 3900:
        message = message[:3850].rsplit('\n', 1)[0] + '\n…（訊息過長已截斷，完整數據請查 Capafy）'
    return message


def main():
    """主函數"""
    global PHASE_5_2_3_ENABLED

    print("=" * 60)
    print("🚀 開明體系 - 股票監控系統")
    if PHASE_5_2_3_ENABLED:
        print("📊 Phase 5.2.3: BDI + 外資籌碼整合版")
    else:
        print("📊 Phase 4 模式")
    print("=" * 60)
    print(f"執行時間: {get_taiwan_time()} (台灣時間)")
    print("=" * 60)

    # 讀取股票清單
    stock_codes = read_stock_list()
    print(f"\n監控股票: {', '.join(stock_codes)}")
    print("=" * 60)


    # Phase 5.2.3: 獲取市場數據
    market_data = None
    bdi_data = None
    foreign_data_all = {}
    calculator = None

    if PHASE_5_2_3_ENABLED:
        print("\n🌐 Phase 5.2.3: 獲取市場數據...")
        try:
            market_data = MarketDataIntegration()
            all_market_data = market_data.fetch_all_data(stock_codes)

            bdi_data = all_market_data.get('bdi')
            foreign_data_all = all_market_data.get('foreign', {})

            calculator = ConfidenceCalculatorV2()

            print("✅ Phase 5.2.3 市場數據獲取完成")
        except Exception as e:
            print(f"⚠️ Phase 5.2.3 數據獲取失敗: {e}")
            print("⚠️ 降級為 Phase 4 模式")
            PHASE_5_2_3_ENABLED = False

    print("\n" + "=" * 60)
    print("📈 開始分析股票...")
    print("=" * 60)

    # 處理每支股票
    NOTIFY_STATUS['failed'] = False
    FETCH_FAILURES.clear()  # 覆蓋狀況只依本輪實際結果，不沿用上一輪
    results = []
    missing_codes = []
    signal_rows = []  # 寫入 Supabase stock_monitor_signals 的最新數據

    for stock_code in stock_codes:
        print(f"\n🔍 分析 {stock_code}...")

        stock_name = get_stock_name(stock_code)
        stock_data = fetch_stock_data(stock_code)

        if not stock_data:
            print(f"❌ {stock_code} 跳過（數據不足）")
            missing_codes.append(stock_code)
            continue

        price = stock_data['price']

        # 計算信心度
        if PHASE_5_2_3_ENABLED and calculator:
            foreign_data = foreign_data_all.get(stock_code)
            bdi_for_stock = market_data.get_bdi_for_stock(stock_code) if market_data else None

            confidence, logic_parts = calculator.calculate_confidence(
                stock_code, stock_data, bdi_for_stock, foreign_data
            )
            signal_type, _, _ = calculator.get_signal_level(confidence)

        else:
            confidence, logic_parts = calculate_confidence_phase4(stock_data)
            signal_type = 'BUY' if confidence >= 0.50 else 'HOLD'

        # 儲存到 Supabase
        db_data = {
            'stock_code': stock_code,
            'stock_name': stock_name,
            'price': price,
            'signal_type': signal_type,
            'confidence': confidence,
            'logic': ', '.join(logic_parts),
            'timestamp': datetime.now(TW_TZ).isoformat()
        }

        if PHASE_5_2_3_ENABLED:
            bdi_for_stock = market_data.get_bdi_for_stock(stock_code) if market_data else None
            foreign_data = foreign_data_all.get(stock_code)
            db_data['bdi_index'] = bdi_for_stock['value'] if bdi_for_stock else None
            db_data['bdi_change_pct'] = bdi_for_stock['change_percent'] if bdi_for_stock else None
            db_data['foreign_net_buy'] = foreign_data['foreign_net'] if foreign_data else None
            db_data['foreign_holding_pct'] = foreign_data['foreign_holding_pct'] if foreign_data else None
            db_data['chip_strength'] = foreign_data['strength'] if foreign_data else None

        save_to_supabase(db_data)

        # 與 Telegram 訊息一致：BUY 才有目標價 +15% / 止損 -5%
        foreign_for_row = foreign_data_all.get(stock_code) if PHASE_5_2_3_ENABLED else None
        signal_rows.append({
            'stock_code': stock_code,
            'stock_name': stock_name,
            'signal': signal_type,
            'confidence': round(confidence, 4),
            'price': round(price, 2),
            'ma20': round(stock_data['ma_20'], 2),
            'ma50': round(stock_data['ma_50'], 2),
            'rsi': round(stock_data['rsi'], 2),
            'macd_status': stock_data['macd_signal'],
            'vol_ratio': round(stock_data['volume_ratio'], 3),
            'foreign_net_buy': foreign_for_row['foreign_net'] if foreign_for_row else None,
            'chip_rating': foreign_for_row['strength'] if foreign_for_row else None,
            'data_date': stock_data['data_date'],
            'foreign_data_date': (foreign_for_row.get('foreign_data_date') or foreign_for_row.get('data_date')) if foreign_for_row else None,
            'target_price': round(price * 1.15, 2) if signal_type == 'BUY' else None,
            'stop_loss': round(price * 0.95, 2) if signal_type == 'BUY' else None,
            'updated_at': datetime.now(TW_TZ).isoformat(),
        })

        results.append({
            'code': stock_code,
            'name': stock_name,
            'signal': signal_type,
            'confidence': confidence,
            'price': price
        })

        print(f"✅ {stock_code} {stock_name}: {signal_type} ({confidence:.1%})")

    # 發送 Telegram 通知
    print("\n" + "=" * 60)
    print("📱 發送 Telegram 通知...")
    version = 'Phase 5.2.3 🆕' if PHASE_5_2_3_ENABLED else 'Phase 4'
    # 限流只依實際偵測標示：有 429 證據才說已偵測到；有缺漏但無證據寫未知；
    # 全數成功才說未偵測到。
    if any(reason == 'rate_limited' for reason in FETCH_FAILURES.values()):
        rate_limit_detected = True
    elif missing_codes:
        rate_limit_detected = None
    else:
        rate_limit_detected = False
    previous = fetch_previous_signals(stock_codes)  # 必須早於下方 upsert
    send_telegram_notification(build_telegram_summary(
        results, len(stock_codes), get_taiwan_time(), version,
        missing_codes=missing_codes, rate_limit_detected=rate_limit_detected,
        foreign_data_date=next((str(r['foreign_data_date']) for r in signal_rows
                                if r.get('foreign_data_date')), ''),
        price_date_line=build_price_date_line(
            [r['data_date'] for r in signal_rows], datetime.now(TW_TZ).strftime('%Y-%m-%d')),
        change_lines=build_change_lines(results, previous)))

    # 各檔最新數據 upsert 到 Supabase（以 stock_code 為衝突鍵）
    if signal_rows:
        print("\n" + "=" * 60)
        print("🗄️ 寫入 Supabase stock_monitor_signals...")
        upsert_stock_signals(signal_rows)

    # 摘要
    print("\n" + "=" * 60)
    print("📊 執行摘要")
    print("=" * 60)
    print(f"分析股票: {len(results)}/{len(stock_codes)}")
    if missing_codes:
        print(f"⚠️ 缺漏 {len(missing_codes)} 支: {', '.join(missing_codes)}")
    print(f"Yahoo 限流: {'已偵測到' if rate_limit_detected is True else '未知（無法確認）' if rate_limit_detected is None else '未偵測到'}")

    buy_signals = [r for r in results if r['signal'] == 'BUY']
    if buy_signals:
        print(f"\n🟢 BUY 信號: {len(buy_signals)} 支")
        for r in buy_signals:
            print(f"  • {r['code']} {r['name']}: {r['confidence']:.1%}")

    print("\n✅ 執行完成")
    print("=" * 60)

    return results


if __name__ == '__main__':
    results = []
    try:
        results = main()
    except KeyboardInterrupt:
        print("\n\n⚠️ 使用者中斷執行")
        sys.exit(0)
    except Exception as e:
        print(f"\n\n❌ 執行錯誤: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

    # 完全沒有取得任何股價數據 → 讓 workflow 失敗，觸發 Telegram 失敗告警
    # （舊版把計數存在 /tmp，每次 Actions 都是新機器，計數永遠歸零，告警不會觸發）
    if not results:
        print("❌ 本次沒有任何股票取得數據，標記為失敗")
        sys.exit(1)

    # 摘要沒送到使用者手上就不算成功；資料已先寫入 Supabase，這裡只負責觸發告警
    if NOTIFY_STATUS['failed']:
        print("❌ Telegram 摘要發送失敗，標記為失敗")
        sys.exit(1)
