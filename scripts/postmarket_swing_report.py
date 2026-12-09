#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 盤後波段戰情室（AI 紀律波段專案的獨立推送）

每個交易日 16:30（台北）收盤後執行，推送一則獨立的 Telegram（不併入股票監控摘要）：
  1. 已持有部位：硬性停損、移動停利價位，今日是否已觸發（明日開盤出場）
  2. 明日波段觀察清單：stocks.txt 逐檔跑 Phase 2 四層濾網（scripts/swing_filter.py）
  3. 券商條件單參數表：觸價進場、硬性停損、移動停利（盤中零盯盤）

參數來源（本檔不寫死任何風控數字）：
  - 資金、檔數、停損、移動停利：risk_rules.yaml（scripts/risk_rules.py 驗證）
  - 濾網門檻：config/swing_filter.json
  - 持股：Supabase swing_positions（active = true）→ Secret POSITIONS_JSON → 本機 positions.yaml
    （repo 是公開的，持股不要寫進 repo）

環境變數（皆為選填）：
  SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY   讀持股、存一份完整報告
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID       推送
  POSITIONS_JSON   [{"stock_code":"2330","entry_price":1000,"shares":1000,"entry_date":"2026-11-20"}]
  ACCOUNT_CAPITAL  總資金，覆蓋 risk_rules.yaml 預設
  FORCE_RUN=1      休市日也照樣產出（手動測試用）
  DRY_RUN=1        只印出訊息，不推送、不寫 Supabase
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import risk_rules as rr  # noqa: E402
import swing_filter  # noqa: E402
from supabase_publisher import _config, build_headers, publish_macro_report  # noqa: E402

TW_TZ = timezone(timedelta(hours=8))
ENTRY_LOOKBACK = 20     # 觸價進場 = 近 20 日最高價 + 1 檔
LIMIT_TICKS = 2         # 觸價後限價 = 觸價 + 2 檔
NEAR_MAX_FAIL = 1       # 只差一關的列入「接近名單」
TELEGRAM_LIMIT = 3900


def fmt(p: Optional[float]) -> str:
    if p is None:
        return '-'
    return f'{p:,.0f}' if p >= 1000 else f'{p:,.2f}'.rstrip('0').rstrip('.')


# ── 持股 ─────────────────────────────────────────────────────────
def load_positions() -> List[rr.Position]:
    cfg = _config()
    if cfg:
        url, key = cfg
        try:
            resp = requests.get(f'{url}/rest/v1/swing_positions', headers=build_headers(key),
                                params={'select': '*', 'active': 'eq.true'}, timeout=20)
            if resp.status_code == 200:
                rows = resp.json()
                print(f'✅ Supabase swing_positions：{len(rows)} 筆持股')
                return rr.parse_positions(rows)
            print(f'⚠️ 讀取 swing_positions 失敗: {resp.status_code} {resp.text[:200]}')
        except rr.RiskRuleError:
            raise
        except Exception as e:
            print(f'⚠️ 讀取 swing_positions 錯誤: {e}')

    raw = (os.getenv('POSITIONS_JSON') or '').strip()
    if raw:
        try:
            rows = json.loads(raw)
            print(f'✅ POSITIONS_JSON：{len(rows)} 筆持股')
            return rr.parse_positions(rows)
        except json.JSONDecodeError as e:
            print(f'⚠️ POSITIONS_JSON 不是合法 JSON: {e}')
    return rr.load_positions()


def peak_close_since(hist, entry_date) -> Optional[float]:
    closes = hist['Close']
    if entry_date is not None:
        closes = closes[[d.date() >= entry_date for d in closes.index]]
    return float(closes.max()) if len(closes) else None


def evaluate_holding(rules: rr.RiskRules, pos: rr.Position, hist) -> Dict:
    last = float(hist['Close'].iloc[-1])
    status = rr.evaluate_position(rules, pos.entry_price, last, peak_close_since(hist, pos.entry_date))
    return {'pos': pos, 'last': last, 'status': status}


# ── 觀察清單 ─────────────────────────────────────────────────────
def entry_plan(rules: rr.RiskRules, hist) -> Dict:
    high_n = float(hist['High'].iloc[-ENTRY_LOOKBACK:].max())
    trigger = rr.round_tick_up(high_n + rr.tick_size(high_n))
    limit = rr.round_tick_up(trigger + LIMIT_TICKS * rr.tick_size(trigger))
    plan = rr.buy_signal_check(rules, trigger)
    plan.update(trigger=trigger, limit=limit, gap_pct=trigger / float(hist['Close'].iloc[-1]) - 1)
    return plan


def evaluate_candidate(rules, cfg, code: str, name: str, ticker, hist, chips) -> Dict:
    fundamentals = swing_filter.fetch_fundamentals(ticker) if ticker is not None else None
    chip_series = chips.daily_net(code, cfg['chip']['investors']) if chips else None
    result = swing_filter.evaluate(code, hist, cfg, fundamentals, chip_series)
    fails = sum(1 for c in result['checks'] if c['ok'] is False)
    return {'code': code, 'name': name, 'close': float(hist['Close'].iloc[-1]),
            'filter': result, 'fails': fails, 'plan': entry_plan(rules, hist)}


# ── 訊息排版 ─────────────────────────────────────────────────────
_ACTION = {rr.HOLD: '✅ 續抱', rr.STOP_LOSS: '🛑 觸及硬停損', rr.TRAIL_EXIT: '💰 觸及移動停利'}


def build_report(rules: rr.RiskRules, today: str, holdings: List[Dict], violations: Dict,
                 candidates: List[Dict], near: List[Dict], missing: List[str]) -> str:
    L = [f'🌙 盤後波段戰情室 {today}',
         f'紀律：純現股｜禁現沖｜禁融資｜硬停損 {rules.hard_stop_loss_pct:.0%}｜'
         f'+{rules.trailing_trigger_pct:.0%} 啟動移動停利、回檔 {rules.trailing_drawdown_pct:.0%} 出清']
    held_codes = [h['pos'].code for h in holdings]
    open_slots = max(0, rules.max_positions - len(held_codes))
    L.append(f'持股 {len(held_codes)}/{rules.max_positions} 檔｜每檔預算 {rules.per_position_budget:,} 元｜'
             f'可新增 {open_slots} 檔')
    for v in violations.get('_portfolio', []):
        L.append(f'⛔ {v}')
    L.append('')

    # 1. 持股
    L.append(f'🛡️ 已持有部位（{len(holdings)}）')
    if not holdings:
        L.append(' 空倉')
    for h in holdings:
        p, s = h['pos'], h['status']
        L.append(f"{_ACTION[s.action]} {p.code} {p.name}  收 {fmt(h['last'])}（{s.pnl_pct:+.1%}）")
        L.append(f'  成本 {fmt(p.entry_price)}｜硬停損 {fmt(s.stop_loss_price)}')
        if s.trailing_active:
            L.append(f'  移動停利 {fmt(s.trailing_stop_price)}（已啟動）')
        else:
            L.append(f'  移動停利未啟動（收盤 ≥ {fmt(s.trailing_trigger_price)} 後啟動）')
        if s.action != rr.HOLD:
            L.append('  ⚠️ 明日開盤無條件出場，不攤平、不改單')
        for v in violations.get(p.code, []):
            L.append(f'  ⛔ {v}')
    for code in missing:
        L.append(f'⚠️ {code} 抓不到股價，請手動確認停損')
    L.append('')

    # 2. 觀察清單
    L.append(f'🎯 明日波段觀察清單（{len(candidates)}）')
    if not candidates:
        L.append(' 今日無標的通過四層濾網，空手也是紀律')
    for c in candidates:
        L.append(f"⭐ {c['code']} {c['name']}  收 {fmt(c['close'])}")
        L.append('  ' + c['filter']['summary'])
        plan = c['plan']
        size = (f"{plan['shares'] // rules.lot_size} 張（約 {plan['est_cost']:,} 元）"
                if plan['shares'] else '一張超出每檔預算，不得進場')
        L.append(f"  觸價 {fmt(plan['trigger'])}（距今 {plan['gap_pct']:+.1%}）｜停損 {fmt(plan['stop_loss_price'])}｜{size}")
    if near:
        L.append(' 接近名單（差一關）：' + '、'.join(
            f"{c['code']}{c['name']}（" + '、'.join(x['name'] for x in c['filter']['checks'] if x['ok'] is False) + '✗）'
            for c in near))
    L.append('')

    # 3. 條件單參數表
    L.append('📋 券商條件單參數表（今晚掛好，盤中不盯盤）')
    rows = []
    for h in holdings:
        p, s = h['pos'], h['status']
        if s.action != rr.HOLD:
            rows.append(f'{p.code} 賣出｜開盤市價出場')
            continue
        rows.append(f'{p.code} 賣出｜停損：成交價 ≤ {fmt(s.effective_stop_price)} 市價賣')
        if not s.trailing_active:
            rows.append(f'{p.code} 賣出｜移動停利：≥ {fmt(s.trailing_trigger_price)} 啟動，'
                        f'自高點回檔 {rules.trailing_drawdown_pct:.0%} 市價賣')
    buyable = [c for c in candidates if c['plan']['shares'] > 0]
    if buyable and not open_slots:
        rows.append(f'持股已滿 {rules.max_positions} 檔，今晚不掛買進單')
    for c in buyable[:open_slots]:
        plan = c['plan']
        rows.append(f"{c['code']} 買進｜觸價：成交價 ≥ {fmt(plan['trigger'])}，限價 {fmt(plan['limit'])}，"
                    f"{plan['shares'] // rules.lot_size} 張現股")
        rows.append(f"{c['code']} 成交後｜停損 ≤ {fmt(plan['stop_loss_price'])} 市價賣；"
                    f"≥ {fmt(plan['trailing_trigger_price'])} 啟動移動停利，回檔 {rules.trailing_drawdown_pct:.0%}")
    if not rows:
        rows.append('無需掛單')
    L.extend(' ' + r for r in rows)
    L.append('')
    L.append('條件單一律選「現股」，勿勾當沖／融資；當日有效單每晚重掛。')
    return '\n'.join(L)


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> List[str]:
    parts, buf = [], ''
    for line in text.split('\n'):
        if buf and len(buf) + len(line) + 1 > limit:
            parts.append(buf)
            buf = ''
        buf += line + '\n'
    if buf.strip():
        parts.append(buf)
    return parts


def send_telegram(text: str) -> bool:
    token, chat_id = os.getenv('TELEGRAM_BOT_TOKEN'), os.getenv('TELEGRAM_CHAT_ID')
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
    print(f'🌙 盤後波段戰情室 {now:%Y-%m-%d %H:%M}（台灣時間）')

    rules = rr.load_rules()          # 違憲設定直接丟例外，寧可不推也不推錯價位
    cfg = swing_filter.load_config()
    positions = load_positions()
    held_codes = [p.code for p in positions]
    watch_codes = read_stock_list()

    # 休市判斷：台積電最新 K 棒不是今天就不推
    _, ref = swing_filter.fetch_history('2330', period='5d')
    if ref is None or ref.empty:
        print('❌ 無法取得 2330 股價，判斷不了是否開盤')
        return 1
    last_bar = ref.index[-1].strftime('%Y-%m-%d')
    if last_bar != today and os.getenv('FORCE_RUN') != '1':
        print(f'ℹ️ 最新 K 棒 {last_bar} ≠ 今天 {today}，視為休市，不推送')
        return 0

    chips = swing_filter.ChipHistory(days=int(cfg['chip'].get('lookback_days') or 5))
    data = {}
    for code in dict.fromkeys(held_codes + watch_codes):
        ticker, hist = swing_filter.fetch_history(code, period='2y')
        if hist is not None and len(hist) >= ENTRY_LOOKBACK:
            data[code] = (ticker, hist)
        else:
            print(f'⚠️ {code} 無足夠股價資料')

    holdings, missing = [], []
    for pos in positions:
        if not pos.name:
            pos.name = STOCK_NAMES.get(pos.code, '')
        if pos.code in data:
            holdings.append(evaluate_holding(rules, pos, data[pos.code][1]))
        else:
            missing.append(pos.code)
    violations = rr.position_violations(rules, positions)

    evaluated = []
    for code in watch_codes:
        if code in held_codes or code not in data:
            continue
        try:
            evaluated.append(evaluate_candidate(rules, cfg, code, STOCK_NAMES.get(code, ''),
                                                *data[code], chips))
        except Exception as e:
            print(f'⚠️ {code} 濾網計算失敗: {e}')
    candidates = [c for c in evaluated if c['filter']['passed']]
    candidates.sort(key=lambda c: c['plan']['gap_pct'])  # 離觸價越近越前面
    near = [c for c in evaluated if not c['filter']['passed'] and c['fails'] <= NEAR_MAX_FAIL][:5]

    report = build_report(rules, today, holdings, violations, candidates, near, missing)
    print('\n' + report)

    if os.getenv('DRY_RUN') == '1':
        print('\nℹ️ DRY_RUN=1，不推送、不寫 Supabase')
        return 0
    send_telegram(report)
    publish_macro_report(report, session_type='postmarket_swing', report_date=today)
    return 0


if __name__ == '__main__':
    sys.exit(main())
