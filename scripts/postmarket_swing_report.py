#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 盤後波段戰情室（Phase 3）

每個交易日 16:30（台北）收盤後執行，推送一則 Telegram：
  1. 明日波段觀察清單：多頭結構 + 低基期 + 非牛皮 + 外資籌碼轉強
  2. 已持有部位：硬性停損價、移動停利價、今日是否已跌破（明日開盤出場）
  3. 券商條件單參數表：觸價進場、硬性停損、移動停利（盤中零盯盤）

資金紀律（寫死在程式，不給參數關掉）：
  - 純現股波段，禁止現沖、禁止融資
  - 單筆最大虧損 -8%（硬性停損 = 進場價 × 0.92）
  - 最多同時持有 3 檔，每檔預算 = 總資金 × 70% ÷ 3（100 萬約 23.3 萬）
  - 獲利 +15% 啟動移動停利，自最高收盤回檔 7% 出清

資料來源：
  - 觀察名單：stocks.txt（或 STOCKS_OVERRIDE）
  - 持股：Supabase swing_positions（active = true），取不到時改讀 POSITIONS_JSON 環境變數
    （repo 是公開的，持股不要寫進 repo 檔案）
  - 股價：yfinance；外資：TWSE T86（沿用 market_data_fetcher）

環境變數（皆為選填，未設定就略過該功能）：
  SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY   讀持股、存一份完整報告
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID       推送
  POSITIONS_JSON   [{"stock_code":"2330","entry_price":1000,"shares":1000,"entry_date":"2026-11-20"}]
  ACCOUNT_CAPITAL  帳戶總資金（元），預設 1,000,000；70% 為核心波段池，平分 3 檔
  FORCE_RUN=1      休市日也照樣產出（手動測試用）
  DRY_RUN=1        只印出訊息，不推送、不寫 Supabase
"""

import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from supabase_publisher import _config, build_headers, publish_macro_report  # noqa: E402

TW_TZ = timezone(timedelta(hours=8))

# ── 資金風控憲法（Phase 1）──────────────────────────────────────────
HARD_STOP_PCT = 0.08           # 單筆最大虧損 -8%
TRAIL_ACTIVATE_GAIN = 0.15     # 最高收盤 ≥ 進場價 +15% 才啟動移動停利
TRAIL_DRAWDOWN = 0.07          # 自最高收盤回檔 7% 出清
DEFAULT_CAPITAL = 1_000_000    # 總資金預設 100 萬
CORE_POOL_RATIO = 0.70         # 70% 核心波段現股池
MAX_POSITIONS = 3              # 最多同時持有 3 檔

# ── 波段濾網（Phase 2 會再升級，先放最小可用版本）────────────────────
LOW_BASE_MAX = 0.60            # 52 週位階 ≤ 60% 視為低基期
MIN_AMPLITUDE = 0.015          # 近 20 日平均日內振幅 ≥ 1.5%，排除牛皮股
MIN_PASS = 3                   # 四項條件至少過三項才進觀察清單
ENTRY_LOOKBACK = 20            # 觸價進場 = 近 20 日最高價 + 1 檔

TELEGRAM_LIMIT = 3900


# ── 台股價格跳動單位 ──────────────────────────────────────────────
def tick_size(price: float) -> float:
    if price < 10:
        return 0.01
    if price < 50:
        return 0.05
    if price < 100:
        return 0.1
    if price < 500:
        return 0.5
    if price < 1000:
        return 1.0
    return 5.0


def round_tick(price: float, up: bool) -> float:
    """依跳動單位取整。進場價往上取；停損價也往上取，確保實際虧損不超過 -8%。"""
    t = tick_size(price)
    n = price / t
    n = math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)
    return round(n * t, 2)


def fmt_price(p: Optional[float]) -> str:
    if p is None:
        return '-'
    return f'{p:,.2f}'.rstrip('0').rstrip('.') if p < 1000 else f'{p:,.0f}'


# ── 指標計算 ─────────────────────────────────────────────────────
def compute_metrics(hist) -> Optional[Dict]:
    """hist：yfinance 日 K（含 Open/High/Low/Close/Volume），至少 70 根。"""
    hist = hist.dropna()
    if len(hist) < 70:
        return None
    close = hist['Close']
    high = hist['High']
    low = hist['Low']

    import pandas as pd
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr14 = float(tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])

    last = float(close.iloc[-1])
    hi52 = float(high.iloc[-250:].max())
    lo52 = float(low.iloc[-250:].min())
    position = (last - lo52) / (hi52 - lo52) if hi52 > lo52 else 0.5
    amplitude = float(((high - low) / prev_close).iloc[-20:].mean())

    return {
        'close': last,
        'ma20': float(close.rolling(20).mean().iloc[-1]),
        'ma60': float(close.rolling(60).mean().iloc[-1]),
        'atr14': atr14,
        'atr_pct': atr14 / last if last else 0.0,
        'high_n': float(high.iloc[-ENTRY_LOOKBACK:].max()),
        'hi52': hi52,
        'lo52': lo52,
        'position52': position,
        'amplitude20': amplitude,
        'data_date': hist.index[-1].strftime('%Y-%m-%d'),
    }


def trail_pct_for(atr_pct: float) -> float:
    # 固定回檔 7%（依風控憲法），保留參數方便日後改用 ATR
    return TRAIL_DRAWDOWN


def per_stock_budget() -> float:
    capital = float(os.getenv('ACCOUNT_CAPITAL') or DEFAULT_CAPITAL)
    return capital * CORE_POOL_RATIO / MAX_POSITIONS


def evaluate_candidate(code: str, name: str, m: Dict, foreign_net: Optional[int]) -> Dict:
    checks = {
        '多頭排列': m['close'] > m['ma20'] > m['ma60'],
        '低基期': m['position52'] <= LOW_BASE_MAX,
        '非牛皮': m['amplitude20'] >= MIN_AMPLITUDE,
        '外資買超': foreign_net is not None and foreign_net > 0,
    }
    passed = sum(checks.values())
    trigger = round_tick(m['high_n'] + tick_size(m['high_n']), up=True)
    hard_stop = round_tick(trigger * (1 - HARD_STOP_PCT), up=True)
    return {
        'code': code,
        'name': name,
        'checks': checks,
        'passed': passed,
        'metrics': m,
        'foreign_net': foreign_net,
        'trigger': trigger,
        'limit': round_tick(trigger + 2 * tick_size(trigger), up=True),
        'hard_stop': hard_stop,
        'trail_pct': trail_pct_for(m['atr_pct']),
        'gap_pct': trigger / m['close'] - 1,
        'trail_activate_at': round_tick(trigger * (1 + TRAIL_ACTIVATE_GAIN), up=True),
    }


def position_size(entry: float) -> Optional[str]:
    """每檔預算內可買的現股數量（優先整張，剩餘預算買零股）。"""
    budget = per_stock_budget()
    shares = int(budget // entry)
    lots, odd = divmod(shares, 1000)
    cost = shares * entry
    if not shares:
        return '預算不足 1 股'
    text = (f'{lots} 張' if lots else '') + (f'＋{odd} 股' if lots and odd else (f'{odd} 股（零股）' if odd else ''))
    return f'{text}（約 {cost:,.0f} 元）'


def evaluate_position(pos: Dict, hist, m: Dict) -> Dict:
    entry = float(pos['entry_price'])
    since = str(pos.get('entry_date') or '')[:10]
    closes = hist['Close']
    if since:
        closes = closes[closes.index.strftime('%Y-%m-%d') >= since]
    highest = float(closes.max()) if len(closes) else m['close']
    highest = max(highest, entry)

    hard_stop = round_tick(entry * (1 - HARD_STOP_PCT), up=True)
    trail_pct = trail_pct_for(m['atr_pct'])
    trail_active = highest >= entry * (1 + TRAIL_ACTIVATE_GAIN)
    trail_stop = round_tick(highest * (1 - trail_pct), up=True) if trail_active else None
    effective = max(hard_stop, trail_stop) if trail_stop else hard_stop
    last = m['close']
    return {
        'code': str(pos['stock_code']),
        'name': pos.get('stock_name') or '',
        'entry': entry,
        'shares': pos.get('shares'),
        'last': last,
        'pnl_pct': last / entry - 1,
        'highest': highest,
        'hard_stop': hard_stop,
        'trail_pct': trail_pct,
        'trail_active': trail_active,
        'trail_stop': trail_stop,
        'trail_activate_at': round_tick(entry * (1 + TRAIL_ACTIVATE_GAIN), up=True),
        'effective_stop': effective,
        'breached': last <= effective,
    }


# ── 資料讀取 ─────────────────────────────────────────────────────
def load_positions() -> List[Dict]:
    cfg = _config()
    if cfg:
        url, key = cfg
        try:
            resp = requests.get(
                f'{url}/rest/v1/swing_positions',
                headers=build_headers(key),
                params={'select': '*', 'active': 'eq.true'},
                timeout=20,
            )
            if resp.status_code == 200:
                rows = resp.json()
                print(f'✅ Supabase swing_positions：{len(rows)} 筆持股')
                return rows
            print(f'⚠️ 讀取 swing_positions 失敗: {resp.status_code} {resp.text[:200]}')
        except Exception as e:
            print(f'⚠️ 讀取 swing_positions 錯誤: {e}')

    raw = (os.getenv('POSITIONS_JSON') or '').strip()
    if raw:
        try:
            rows = json.loads(raw)
            print(f'✅ POSITIONS_JSON：{len(rows)} 筆持股')
            return rows
        except json.JSONDecodeError as e:
            print(f'⚠️ POSITIONS_JSON 不是合法 JSON: {e}')
    return []


def fetch_history(code: str):
    import yfinance as yf
    for suffix in ('.TW', '.TWO'):  # 上市、上櫃
        try:
            hist = yf.Ticker(f'{code}{suffix}').history(period='1y', auto_adjust=False)
            if hist is not None and len(hist.dropna()) >= 70:
                return hist.dropna()
        except Exception as e:
            print(f'⚠️ {code}{suffix} 股價抓取失敗: {e}')
    return None


def fetch_foreign_table() -> Dict[str, Dict]:
    try:
        from market_data_fetcher import ForeignInvestmentFetcher
        return ForeignInvestmentFetcher._get_t86_table() or {}
    except Exception as e:
        print(f'⚠️ T86 外資資料取得失敗: {e}')
        return {}


# ── 訊息排版 ─────────────────────────────────────────────────────
def build_report(today: str, candidates: List[Dict], near: List[Dict],
                 positions: List[Dict], t86_date: Optional[str]) -> str:
    L = []
    L.append(f'🌙 盤後波段戰情室 {today}')
    L.append('紀律：純現股｜禁現沖｜禁融資｜單筆停損 -8%｜+15% 啟動移動停利、回檔 7% 出清')
    open_slots = max(0, MAX_POSITIONS - len(positions))
    L.append(f'持股 {len(positions)}/{MAX_POSITIONS} 檔｜每檔預算 {per_stock_budget():,.0f} 元｜可新增 {open_slots} 檔')
    if len(positions) > MAX_POSITIONS:
        L.append(f'🚨 持股超過 {MAX_POSITIONS} 檔上限，先處理最弱部位，不得新增')
    L.append('')

    # 1. 持股
    L.append(f'🛡️ 已持有部位（{len(positions)}）')
    if not positions:
        L.append(' 無持股資料（Supabase swing_positions 或 POSITIONS_JSON）')
    for p in sorted(positions, key=lambda x: x['breached'], reverse=True):
        head = '🚨' if p['breached'] else '✅'
        L.append(f"{head} {p['code']} {p['name']}  收 {fmt_price(p['last'])}（{p['pnl_pct']:+.1%}）")
        L.append(f"  成本 {fmt_price(p['entry'])}｜硬停損 {fmt_price(p['hard_stop'])}")
        if p['trail_active']:
            L.append(f"  移動停利 {fmt_price(p['trail_stop'])}（最高 {fmt_price(p['highest'])} 回檔 {p['trail_pct']:.0%}）")
        else:
            L.append(f"  移動停利未啟動（收盤站上 {fmt_price(p['trail_activate_at'])} 後啟動，回檔 {p['trail_pct']:.0%}）")
        L.append(f"  ➜ 明日有效停損 {fmt_price(p['effective_stop'])}")
        if p['breached']:
            L.append('  ⚠️ 今日收盤已跌破，明日開盤無條件出場，不攤平、不改單')
    L.append('')

    # 2. 觀察清單
    L.append(f'🎯 明日波段觀察清單（{len(candidates)}）')
    if not candidates:
        L.append(' 今日無符合條件標的，空手也是紀律')
    for c in candidates:
        m = c['metrics']
        flags = ' '.join(('✓' if ok else '✗') + k for k, ok in c['checks'].items())
        fn = c['foreign_net']
        L.append(f"⭐ {c['code']} {c['name']}  收 {fmt_price(m['close'])}  [{c['passed']}/4]")
        L.append(f"  {flags}")
        L.append(f"  52週位階 {m['position52']:.0%}｜振幅 {m['amplitude20']:.1%}｜外資 "
                 + (f'{fn:+,}張' if fn is not None else '無資料'))
        size = position_size(c['trigger'])
        L.append(f"  觸價 {fmt_price(c['trigger'])}（距今 {c['gap_pct']:+.1%}）→ 停損 {fmt_price(c['hard_stop'])}"
                 + f"｜建議 {size}")
    if near:
        L.append(' 接近名單：' + '、'.join(f"{c['code']}{c['name']}[{c['passed']}/4]" for c in near))
    if t86_date:
        L.append(f' （外資資料日 {t86_date}）')
    L.append('')

    # 3. 條件單參數表
    L.append('📋 券商條件單參數表（今晚掛好，盤中不盯盤）')
    rows = []
    for p in positions:
        if p['breached']:
            rows.append(f"{p['code']} 賣出｜開盤市價出場（已破 {fmt_price(p['effective_stop'])}）")
            continue
        rows.append(f"{p['code']} 賣出｜停損：成交價 ≤ {fmt_price(p['effective_stop'])} 市價賣")
        if p['trail_active']:
            rows.append(f"{p['code']} 賣出｜移動停利：自高點回檔 {p['trail_pct']:.0%}（基準 {fmt_price(p['highest'])}）")
        else:
            rows.append(f"{p['code']} 賣出｜觸價啟動移動停利：≥ {fmt_price(p['trail_activate_at'])} 後回檔 {p['trail_pct']:.0%}")
    if candidates and not open_slots:
        rows.append(f'持股已滿 {MAX_POSITIONS} 檔，今晚不掛買進單')
    for c in candidates[:open_slots]:
        rows.append(f"{c['code']} 買進｜觸價：成交價 ≥ {fmt_price(c['trigger'])}，限價 {fmt_price(c['limit'])}，現股")
        rows.append(f"{c['code']} 成交後｜停損 ≤ {fmt_price(c['hard_stop'])} 市價賣；"
                    f"≥ {fmt_price(c['trail_activate_at'])}（+15%）後啟動移動停利回檔 {c['trail_pct']:.0%}")
    if not rows:
        rows.append('無需掛單')
    L.extend(' ' + r for r in rows)
    L.append('')
    L.append('條件單一律選「現股」，勿勾當沖／融資；當日有效單每晚重掛。')
    return '\n'.join(L)


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> List[str]:
    parts, buf = [], ''
    for line in text.split('\n'):
        if len(buf) + len(line) + 1 > limit and buf:
            parts.append(buf)
            buf = ''
        buf += line + '\n'
    if buf.strip():
        parts.append(buf)
    return parts


def send_telegram(text: str) -> bool:
    token = os.getenv('TELEGRAM_BOT_TOKEN')
    chat_id = os.getenv('TELEGRAM_CHAT_ID')
    if not token or not chat_id:
        print('⚠️ Telegram 未配置，跳過推送')
        return False
    ok = True
    for part in split_message(text):
        try:
            r = requests.post(f'https://api.telegram.org/bot{token}/sendMessage',
                              json={'chat_id': chat_id, 'text': part}, timeout=15)
            if r.status_code != 200:
                print(f'⚠️ Telegram 發送失敗: {r.status_code} {r.text[:200]}')
                ok = False
        except Exception as e:
            print(f'❌ Telegram 錯誤: {e}')
            ok = False
    if ok:
        print('✅ Telegram 已推送')
    return ok


# ── 主流程 ───────────────────────────────────────────────────────
def main() -> int:
    from stock_monitor import read_stock_list, STOCK_NAMES

    now = datetime.now(TW_TZ)
    today = now.strftime('%Y-%m-%d')
    dry_run = os.getenv('DRY_RUN') == '1'
    force = os.getenv('FORCE_RUN') == '1'
    print(f'🌙 盤後波段戰情室 {now:%Y-%m-%d %H:%M}（台灣時間）')

    watch_codes = read_stock_list()
    positions_raw = load_positions()
    held_codes = [str(p['stock_code']) for p in positions_raw]

    # 休市判斷：用台積電最新 K 棒日期
    ref = fetch_history('2330')
    if ref is None:
        print('❌ 無法取得 2330 股價，判斷不了是否開盤')
        return 1
    last_bar = ref.index[-1].strftime('%Y-%m-%d')
    if last_bar != today and not force:
        print(f'ℹ️ 最新 K 棒日期 {last_bar} ≠ 今天 {today}，視為休市，不推送')
        return 0

    t86 = fetch_foreign_table()
    try:
        from market_data_fetcher import ForeignInvestmentFetcher
        t86_date = ForeignInvestmentFetcher._t86_date
    except Exception:
        t86_date = None

    histories: Dict[str, object] = {'2330': ref}
    metrics: Dict[str, Dict] = {}
    for code in dict.fromkeys(watch_codes + held_codes):
        hist = histories.get(code)
        if hist is None:
            hist = fetch_history(code)
        if hist is None:
            print(f'⚠️ {code} 無足夠股價資料，略過')
            continue
        histories[code] = hist
        m = compute_metrics(hist)
        if m:
            metrics[code] = m

    positions = []
    for p in positions_raw:
        code = str(p['stock_code'])
        if code not in metrics or not p.get('entry_price'):
            print(f'⚠️ 持股 {code} 缺股價或成本價，略過')
            continue
        p.setdefault('stock_name', STOCK_NAMES.get(code, ''))
        positions.append(evaluate_position(p, histories[code], metrics[code]))

    evaluated = []
    for code in watch_codes:
        if code not in metrics or code in held_codes:
            continue
        fn = t86.get(code, {}).get('net') if t86 else None
        evaluated.append(evaluate_candidate(code, STOCK_NAMES.get(code, ''), metrics[code], fn))
    evaluated.sort(key=lambda c: (c['passed'], -c['metrics']['position52']), reverse=True)
    candidates = [c for c in evaluated if c['passed'] >= MIN_PASS and c['checks']['多頭排列']]
    near = [c for c in evaluated if c not in candidates and c['passed'] >= MIN_PASS - 1][:5]

    report = build_report(today, candidates, near, positions, t86_date)
    print('\n' + report)

    if dry_run:
        print('\nℹ️ DRY_RUN=1，不推送、不寫 Supabase')
        return 0
    send_telegram(report)
    publish_macro_report(report, session_type='postmarket_swing', report_date=today)
    return 0


if __name__ == '__main__':
    sys.exit(main())
