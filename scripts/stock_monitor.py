#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 股票監控系統
Phase 5.2.3: 整合 BDI + 外資籌碼
"""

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

from supabase_publisher import upsert_stock_signals
import risk_rules as rr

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

# 波段進場濾網（Phase 2：低基期 + ROE/FCF + 籌碼轉強 + 排除牛皮）
try:
    import swing_filter
    SWING_FILTER_ENABLED = True
except ImportError as e:
    print(f"⚠️ 波段濾網模組未找到: {e}")
    SWING_FILTER_ENABLED = False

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


def get_stock_name(stock_code: str) -> str:
    """獲取股票名稱"""
    if stock_code in STOCK_NAMES and STOCK_NAMES[stock_code] != stock_code:
        return STOCK_NAMES[stock_code]

    try:
        ticker = yf.Ticker(f"{stock_code}.TW")
        info = ticker.info
        name = info.get('longName', '') or info.get('shortName', '') or stock_code
        if name and name != stock_code:
            name = name.replace(' Co Ltd', '').replace(' Corp', '').replace(' Inc', '').strip()
            STOCK_NAMES[stock_code] = name
            return name
    except Exception as e:
        print(f"⚠️ 無法抓取 {stock_code} 的名稱: {e}")

    return stock_code


def fetch_stock_data(stock_code: str) -> Optional[Dict]:
    """獲取股票技術數據"""
    try:
        ticker = yf.Ticker(f"{stock_code}.TW")
        # 6 個月資料：確保 MA50、MACD、Wilder RSI 都有足夠暖機期
        hist = ticker.history(period="6mo")
        hist = hist.dropna()

        if hist.empty or len(hist) < 60:
            print(f"⚠️ {stock_code}: 數據不足")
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
            'data_date': hist.index[-1].strftime('%Y-%m-%d'),
            'closes': hist['Close'],  # 供持有部位計算進場後最高收盤價（不寫入資料庫）
        }

    except Exception as e:
        print(f"❌ {stock_code} 數據抓取失敗: {e}")
        return None


def save_to_supabase(data: Dict) -> bool:
    """儲存到 Supabase"""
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
            return False

    except Exception as e:
        print(f"❌ Telegram 錯誤: {e}")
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

    # 停損／移動停利由風控憲法（risk_rules.yaml）統一附加
    return message


def peak_close_since(closes, entry_date) -> Optional[float]:
    """進場日（含）之後的最高收盤價"""
    if closes is None or len(closes) == 0:
        return None
    if entry_date is None:
        return None
    try:
        idx_dates = [d.date() for d in closes.index]
        vals = [float(v) for d, v in zip(idx_dates, closes.values) if d >= entry_date]
        return max(vals) if vals else None
    except Exception:
        return None


def load_positions_from_sources():
    """
    持股來源（repo 公開，不 commit 持股）：
      1. Supabase swing_positions（active = true，需 service role 金鑰）
      2. GitHub Secret POSITIONS_JSON
      3. 本機 positions.yaml（gitignore）
    """
    key = SUPABASE_SERVICE_ROLE_KEY
    if SUPABASE_URL and key:
        try:
            resp = requests.get(
                f'{SUPABASE_URL.rstrip("/")}/rest/v1/swing_positions',
                headers={'apikey': key, 'Authorization': f'Bearer {key}'},
                params={'select': '*', 'active': 'eq.true'},
                timeout=20,
            )
            if resp.status_code == 200:
                rows = resp.json()
                print(f"✅ Supabase swing_positions：{len(rows)} 筆持股")
                return rr.parse_positions(rows)
            print(f"⚠️ 讀取 swing_positions 失敗: {resp.status_code} {resp.text[:200]}")
        except rr.RiskRuleError:
            raise
        except Exception as e:
            print(f"⚠️ 讀取 swing_positions 錯誤: {e}")

    raw = (os.getenv('POSITIONS_JSON') or '').strip()
    if raw:
        try:
            rows = json.loads(raw)
            print(f"✅ POSITIONS_JSON：{len(rows)} 筆持股")
            return rr.parse_positions(rows)
        except json.JSONDecodeError as e:
            print(f"⚠️ POSITIONS_JSON 不是合法 JSON: {e}")

    return rr.load_positions()


def build_positions_section(rules, positions, data_by_code) -> str:
    """持有部位：硬停損／移動停利價位與違規標示"""
    if not positions:
        return "📌 持有部位: 空倉\n\n"
    violations = rr.position_violations(rules, positions)
    text = f"📌 持有部位（{len(positions)}/{rules.max_positions} 檔）\n"
    for v in violations.get('_portfolio', []):
        text += f"⛔ 風控違規: {v}\n"
    for pos in positions:
        if not pos.name:
            pos.name = STOCK_NAMES.get(pos.code, '')
        data = data_by_code.get(pos.code)
        if not data:
            text += f"⚠️ {pos.code} {pos.name} 無法取得價格，請手動確認停損價 {rules.stop_loss_price(pos.entry_price):.2f}\n"
            continue
        peak = peak_close_since(data.get('closes'), pos.entry_date)
        status = rr.evaluate_position(rules, pos.entry_price, data['price'], peak)
        text += rr.format_position_line(rules, pos, data['price'], status, violations.get(pos.code, []))
    return text + "\n"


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

    # Phase 1 風控憲法：讀不到或違規直接中止（寧可不推，也不推錯的停損價）
    rules = rr.load_rules()
    positions = load_positions_from_sources()
    print(f"🛡️ 風控憲法: 每檔預算 {rules.per_position_budget:,}，硬停損 {rules.hard_stop_loss_pct:.0%}，持有 {len(positions)} 檔")
    for pos in positions:
        if pos.name and pos.code not in STOCK_NAMES:
            STOCK_NAMES[pos.code] = pos.name
        if pos.code not in stock_codes:
            stock_codes.append(pos.code)
    held_codes = [p.code for p in positions]

    print(f"\n監控股票: {', '.join(stock_codes)}")
    print("=" * 60)

    # 初始化 Telegram 訊息
    telegram_message = "📊 股票監控摘要\n"
    telegram_message += f"時間: {get_taiwan_time()} (台灣時間)\n"

    if PHASE_5_2_3_ENABLED:
        telegram_message += "版本: Phase 5.2.3 🆕\n\n"
    else:
        telegram_message += "版本: Phase 4\n\n"
    telegram_message += rr.format_constitution_header(rules) + "\n"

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

    # 波段濾網：設定與近 N 日法人籌碼（整批抓一次）
    swing_cfg = None
    chip_history = None
    if SWING_FILTER_ENABLED:
        try:
            swing_cfg = swing_filter.load_config()
            chip_history = swing_filter.ChipHistory(days=int(swing_cfg['chip'].get('lookback_days') or 5))
        except Exception as e:
            print(f"⚠️ 波段濾網初始化失敗，本次略過: {e}")
            swing_cfg = None

    print("\n" + "=" * 60)
    print("📈 開始分析股票...")
    print("=" * 60)

    # 處理每支股票
    results = []
    signal_rows = []  # 寫入 Supabase stock_monitor_signals 的最新數據
    stock_messages = []  # (code, signal_type, confidence, price, message)，風控檢查後再組合
    data_by_code = {}

    for stock_code in stock_codes:
        print(f"\n🔍 分析 {stock_code}...")

        stock_name = get_stock_name(stock_code)
        stock_data = fetch_stock_data(stock_code)

        if not stock_data:
            print(f"❌ {stock_code} 跳過（數據不足）")
            continue
        data_by_code[stock_code] = stock_data

        price = stock_data['price']

        # 計算信心度
        if PHASE_5_2_3_ENABLED and calculator:
            foreign_data = foreign_data_all.get(stock_code)
            bdi_for_stock = market_data.get_bdi_for_stock(stock_code) if market_data else None

            confidence, logic_parts = calculator.calculate_confidence(
                stock_code, stock_data, bdi_for_stock, foreign_data
            )
            message = calculator.format_telegram_message(
                stock_code, stock_name, price, confidence, logic_parts,
                bdi_for_stock, foreign_data
            )
            signal_type, _, _ = calculator.get_signal_level(confidence)

        else:
            confidence, logic_parts = calculate_confidence_phase4(stock_data)
            message = format_message_phase4(stock_code, stock_name, price, confidence, logic_parts)
            signal_type = 'BUY' if confidence >= 0.50 else 'HOLD'

        # 波段濾網：附在訊息後；gate_buy_signal=true 時，沒通過就把 BUY 降為 HOLD
        swing_result = None
        if swing_cfg is not None:
            try:
                ticker, hist_long = swing_filter.fetch_history(stock_code, period='2y')
                if hist_long is not None:
                    fundamentals = swing_filter.fetch_fundamentals(ticker)
                    chip_series = chip_history.daily_net(stock_code, swing_cfg['chip']['investors'])
                    swing_result = swing_filter.evaluate(stock_code, hist_long, swing_cfg,
                                                         fundamentals, chip_series)
                    print(f"🧭 {stock_code} 波段濾網: {'通過' if swing_result['passed'] else '未通過'} "
                          f"({swing_result['summary']})")
            except Exception as e:
                print(f"⚠️ {stock_code} 波段濾網計算失敗: {e}")
        if swing_result is not None:
            message += swing_filter.format_block(swing_result)
            logic_parts.append(f"波段濾網:{swing_result['summary']}")
            if signal_type == 'BUY' and not swing_result['passed'] and swing_cfg.get('gate_buy_signal'):
                signal_type = 'HOLD'
                message += " ⛔ 技術面雖達 BUY，但未通過波段濾網 → 降為 HOLD\n"

        stock_messages.append((stock_code, signal_type, confidence, price, message))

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

        # 與 Telegram 訊息一致：BUY 才有停損價（風控憲法 -8%）與移動停利啟動價（存於 target_price）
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
            'target_price': rules.trailing_trigger_price(price) if signal_type == 'BUY' else None,
            'stop_loss': rules.stop_loss_price(price) if signal_type == 'BUY' else None,
            'updated_at': datetime.now(TW_TZ).isoformat(),
        })

        results.append({
            'code': stock_code,
            'name': stock_name,
            'signal': signal_type,
            'confidence': confidence
        })

        print(f"✅ {stock_code} {stock_name}: {signal_type} ({confidence:.1%})")

    # 風控檢查：持有部位 + BUY 訊號檔數／預算
    telegram_message += build_positions_section(rules, positions, data_by_code)

    plans = {c: rr.buy_signal_check(rules, p) for c, sig, _, p, _ in stock_messages if sig == 'BUY'}
    # 只有買得起（至少一張）的 BUY 才參與名額分配，依信心度由高到低
    buy_ranked = [c for c, sig, conf, _, _ in sorted(stock_messages, key=lambda x: -x[2])
                  if sig == 'BUY' and plans[c]['shares'] > 0]
    slot_result = rr.allocate_buy_slots(rules, buy_ranked, held_codes)
    for code, sig, conf, price, message in stock_messages:
        if sig == 'BUY':
            if code in held_codes:
                message += "\nℹ️ 已持有，停損／停利價位見上方持有部位\n"
            else:
                message += rr.format_buy_plan(rules, plans[code], slot_result.get(code))
        telegram_message += message + "\n"

    # 發送 Telegram 通知
    print("\n" + "=" * 60)
    print("📱 發送 Telegram 通知...")
    send_telegram_notification(telegram_message)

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
