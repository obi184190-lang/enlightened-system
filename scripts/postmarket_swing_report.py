#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 盤後波段戰情室（AI 紀律波段專案的獨立推送）

每個交易日 17:00（台北）開始執行、18:30 前送達，推送一則獨立的 Telegram（不併入股票監控摘要）：
  1. 已持有部位：硬性停損、移動停利價位，今日是否已觸發（明日開盤出場）
  2. 明日波段觀察清單：全市場上市櫃普通股海選（SniperHunter_Core.py 四層漏斗），取評分前 5 名
  3. 券商條件單參數表：觸價進場、硬性停損、移動停利（盤中零盯盤）

參數來源（本檔不寫死任何風控數字）：
  - 資金、檔數、停損、移動停利：risk_rules.yaml（scripts/risk_rules.py 驗證）
  - 濾網門檻：config/swing_filter.json
  - 持股：Supabase swing_positions（active = true）→ Secret POSITIONS_JSON → 本機 positions.yaml
    （repo 是公開的，持股不要寫進 repo）

環境變數（皆為選填）：
  SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY   讀持股、存一份公開版報告（不含持股與資金）
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID       推送
  POSITIONS_JSON   [{"stock_code":"2330","entry_price":1000,"shares":1000,"entry_date":"2026-11-20"}]
  ACCOUNT_CAPITAL  總資金，覆蓋 risk_rules.yaml 預設
  SNIPER_CODES     只掃指定代號（逗號分隔），測試用；未設定則掃全市場
  FORCE_RUN=1      休市日也照樣產出（手動測試用）
  DRY_RUN=1        只印出訊息，不推送、不寫 Supabase
"""

import contextlib
import io
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import risk_rules as rr  # noqa: E402
import SniperHunter_Core as sniper  # noqa: E402
import swing_filter  # noqa: E402
from supabase_publisher import (_config, build_headers, delete_stock_signals_by_signal,  # noqa: E402
                                publish_macro_report, upsert_stock_signals)

TW_TZ = timezone(timedelta(hours=8))
ENTRY_LOOKBACK = 20     # 觸價進場 = 近 20 日最高價 + 1 檔
LIMIT_TICKS = 2         # 觸價後限價 = 觸價 + 2 檔
TOP_N = 5               # 報告顯示評分前 5 名，供人工拍板
NEAR_MISS_TOP_N = 5     # 差一點名單（過三層、差一層）顯示前 5 名
NEAR_MISS_EVAL_LIMIT = 100  # 技術面差一層者第二輪補抓基本面的上限（依接近門檻排序）
SWING_TOP_N = 20        # 另保留評分前 20 名寫入監控訊號表（signal=SWING），供 Capafy 查詢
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


def scan_market(rules: rr.RiskRules, cfg: Dict, skip_codes: List[str]) -> Dict:
    """全市場海選：四層漏斗全過、買得起一張的，依評分取前 TOP_N。"""
    stocks = sniper.get_all_tw_tickers()
    print(f'📋 全市場 {len(stocks)} 檔上市櫃普通股，開始四層漏斗...')
    chips = swing_filter.ChipHistory(days=int(cfg['chip'].get('lookback_days') or 5))
    hits, near_misses, near_candidates = [], [], []
    for i, st in enumerate(stocks):
        if st['code'] in skip_codes:
            continue
        res = sniper.analyze_stock(st, cfg, chips, rules,
                                   near_misses=near_misses,
                                   near_miss_candidates=near_candidates)
        if res:
            hits.append(res)
            print(f"✨ 命中 {res['name']}({res['code']}) 評分 {res['score']}")
        if (i + 1) % 50 == 0:  # 避免 Yahoo Finance 限流
            time.sleep(1.5)
    # 第二輪：技術面恰好差一層者補抓基本面/籌碼，確認是否只差這一層。
    # 依接近門檻排序取上限，避免全市場多抓基本面拖慢/觸發限流；命中掃描已先完成不受影響。
    near_candidates.sort(key=lambda c: c['penalty'])
    eval_candidates = near_candidates[:NEAR_MISS_EVAL_LIMIT]
    if len(near_candidates) > len(eval_candidates):
        print(f"ℹ️ 技術面差一層候選 {len(near_candidates)} 檔，"
              f"只補評估最接近門檻的 {len(eval_candidates)} 檔")
    for i, cand in enumerate(eval_candidates):
        entry = sniper.evaluate_near_miss_candidate(cand['stock_info'], cfg, chips)
        if entry:
            near_misses.append(entry)
        if (i + 1) % 50 == 0:
            time.sleep(1.5)
    hit_codes = {h['code'] for h in hits}
    near_misses = [n for n in near_misses if n['code'] not in hit_codes]
    near_misses.sort(key=lambda r: r['score'], reverse=True)
    near_top = near_misses[:NEAR_MISS_TOP_N]
    for n in near_top:
        print(f"🔍 差一點 {n['name']}({n['code']}) 差在{n['failed_layer']}：{n['failed_detail']}")
    ranked = sorted(hits, key=lambda r: r['score'], reverse=True)
    top = ranked[:TOP_N]
    for row in top:
        _, hist = swing_filter.fetch_history(row['code'], period='3mo')
        row['plan'] = entry_plan(rules, hist) if hist is not None and len(hist) >= ENTRY_LOOKBACK else None
    # 報告仍只顯示前 TOP_N；swing_top 保留前 SWING_TOP_N 名供寫入監控訊號表
    return {'scanned': len(stocks), 'hits': len(hits), 'top': top,
            'swing_top': ranked[:SWING_TOP_N], 'near_misses': near_top}


# ── 海選結果寫入監控訊號表 ───────────────────────────────────────
def read_core_codes(path: str = None) -> set:
    """讀 stocks.txt 核心監控清單代號（海選寫入時跳過，避免覆蓋盤中完整指標）。"""
    if path is None:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'stocks.txt')
    codes = set()
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    codes.add(line.split(',')[0].strip())
    except FileNotFoundError:
        print('⚠️ stocks.txt 未找到，海選寫入不跳過任何代號')
    return codes


def build_swing_signal_rows(hits: List[Dict], core_codes: set, scan_date: str = None) -> List[Dict]:
    """把海選 hits 組成 stock_monitor_signals 的列（signal='SWING'）。

    跳過核心清單代號；confidence = score/100 夾在 0~1；plan 只有報告前 5 名有，
    其餘 target_price 為 None。技術指標欄位（ma20/ma50/rsi/macd/chip_rating）留空。
    """
    now = datetime.now(TW_TZ).isoformat()
    rows = []
    for h in hits:
        code = str(h['code'])
        if code in core_codes:
            continue
        plan = h.get('plan') or {}
        rows.append({
            'stock_code': code,
            'stock_name': h.get('name'),
            'signal': 'SWING',
            'confidence': round(max(0.0, min(1.0, (h.get('score') or 0) / 100)), 4),
            'price': h.get('close_price'),
            'ma20': None,
            'ma50': None,
            'rsi': None,
            'macd_status': None,
            'vol_ratio': h.get('vol_ratio'),
            'foreign_net_buy': h.get('chip_net_lots'),
            'chip_rating': None,
            'data_date': scan_date or h.get('scan_date'),
            'target_price': plan.get('trigger'),
            'stop_loss': h.get('stop_loss_price'),
            'updated_at': now,
        })
    return rows


def publish_swing_signals(scan: Dict, today: str) -> None:
    """清掉上一批 SWING 列後，寫入本批海選前段（失敗只警告，不影響報告推送）。"""
    rows = build_swing_signal_rows(scan.get('swing_top', []), read_core_codes(), today)
    delete_stock_signals_by_signal('SWING')
    if rows:
        print(f'🗄️ 海選 {len(rows)} 檔寫入 stock_monitor_signals（signal=SWING）...')
        upsert_stock_signals(rows)
    else:
        print('ℹ️ 本批海選無可寫入的 SWING 列（無命中或皆為核心清單）')


# ── 訊息排版 ─────────────────────────────────────────────────────
_ACTION = {rr.HOLD: '✅ 續抱', rr.STOP_LOSS: '🛑 觸及硬停損', rr.TRAIL_EXIT: '💰 觸及移動停利'}


def scan_lines(rules: rr.RiskRules, scan: Dict, show_size: bool = True) -> List[str]:
    """海選與差一點名單。張數與金額是由總資金算出來的，公開版要用 show_size=False。"""
    candidates = scan['top']
    L = []
    # 2. 全市場海選
    L.append(f"🎯 明日波段觀察清單｜全市場海選 {scan['scanned']} 檔，通過 {scan['hits']} 檔，取前 {len(candidates)}")
    if not candidates:
        L.append(' 今日全市場無標的通過四層漏斗，維持現金觀望')
    for n, c in enumerate(candidates, 1):
        chip = f"{c['chip_net_lots']:+,}張" if c['chip_net_lots'] is not None else '無資料'
        L.append(f"{n}. {c['code']} {c['name']}  收 {fmt(c['close_price'])}（評分 {c['score']}）")
        L.append(f"  ROE {c['roe_pct']}%｜PE {c['pe']}｜高點回檔 {c['drawdown_52w_pct']}%｜ATR {c['atr_pct']}%｜法人 {chip}")
        plan = c['plan']
        if plan:
            line = f"  觸價 {fmt(plan['trigger'])}（距今 {plan['gap_pct']:+.1%}）｜停損 {fmt(plan['stop_loss_price'])}"
            if show_size:
                size = (f"{plan['shares'] // rules.lot_size} 張（約 {plan['est_cost']:,} 元）"
                        if plan['shares'] else '一張超出每檔預算')
                line += f'｜{size}'
            L.append(line)
    L.append('')

    # 2b. 差一點名單（過三層、差一層；純資訊，不掛單、不寫入 SWING）
    near_misses = scan.get('near_misses') or []
    L.append(f'🔍 差一點名單（過三層、差一層，取前 {len(near_misses)}）')
    if not near_misses:
        L.append(' 今日無只差一層的標的')
    for n, c in enumerate(near_misses, 1):
        L.append(f"{n}. {c['code']} {c['name']}  收 {fmt(c['close_price'])}｜差在{c['failed_layer']}：{c['failed_detail']}")
    L.append('')
    return L


def build_public_report(rules: rr.RiskRules, today: str, scan: Dict) -> str:
    """存進 daily_macro_reports 的版本：該表開放匿名讀取，Capafy 也會讀。

    刻意不接收持股參數，之後不管怎麼改都不會把持股帶進來；也不含資金、張數與檔數。
    """
    return '\n'.join([f'🌙 盤後波段戰情室 {today}', ''] + scan_lines(rules, scan, show_size=False)
                     + ['僅為量化篩選結果，不構成投資建議。'])


def build_report(rules: rr.RiskRules, today: str, holdings: List[Dict], violations: Dict,
                 scan: Dict, missing: List[str]) -> str:
    candidates = scan['top']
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

    # 2. 全市場海選與差一點名單
    L.extend(scan_lines(rules, scan))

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
    buyable = [c for c in candidates if c['plan'] and c['plan']['shares'] > 0]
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
            # 例外訊息可能含帶有 bot token 的網址，只印類型
            print(f'❌ Telegram 錯誤: {type(e).__name__}')
            ok = False
    if ok:
        print('✅ Telegram 已推送')
    return ok


# ── 公開 log 保護 ────────────────────────────────────────────────
def in_public_log() -> bool:
    """repo 是公開的，GitHub Actions 的 log 任何人都看得到。"""
    return os.getenv('GITHUB_ACTIONS') == 'true'


@contextlib.contextmanager
def mute_in_public_log():
    """處理持股時靜音：抓價失敗的訊息會帶出持股代號。"""
    if not in_public_log():
        yield
        return
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield
    finally:
        logging.disable(logging.NOTSET)


def public_summary(report: str, scan: Dict) -> str:
    """給公開 log 看的摘要：不含持股、成本、停損價與資金規模。"""
    top = '、'.join(f"{c['code']} {c['name']}" for c in scan['top']) or '無'
    return (f"📄 報告已產生（{len(report)} 字）。公開 log 不印全文，完整內容只送 Telegram\n"
            f"海選 {scan['scanned']} 檔，通過 {scan['hits']} 檔，觀察清單：{top}")


# ── 主流程 ───────────────────────────────────────────────────────
def main() -> int:
    now = datetime.now(TW_TZ)
    today = now.strftime('%Y-%m-%d')
    print(f'🌙 盤後波段戰情室 {now:%Y-%m-%d %H:%M}（台灣時間）')

    rules = rr.load_rules()          # 違憲設定直接丟例外，寧可不推也不推錯價位
    cfg = swing_filter.load_config()
    positions = load_positions()
    held_codes = [p.code for p in positions]

    # 休市判斷：台積電最新 K 棒不是今天就不推
    _, ref = swing_filter.fetch_history('2330', period='5d')
    if ref is None or ref.empty:
        print('❌ 無法取得 2330 股價，判斷不了是否開盤')
        return 1
    last_bar = ref.index[-1].strftime('%Y-%m-%d')
    if last_bar != today and os.getenv('FORCE_RUN') != '1':
        print(f'ℹ️ 最新 K 棒 {last_bar} ≠ 今天 {today}，視為休市，不推送')
        return 0

    holdings, missing = [], []
    with mute_in_public_log():
        for pos in positions:
            _, hist = swing_filter.fetch_history(pos.code, period='2y')
            if hist is not None and len(hist):
                holdings.append(evaluate_holding(rules, pos, hist))
            else:
                missing.append(pos.code)
    violations = rr.position_violations(rules, positions)

    scan = scan_market(rules, cfg, held_codes)
    if scan['scanned'] == 0:
        print('❌ 取不到全市場股票清單')
        return 1

    report = build_report(rules, today, holdings, violations, scan, missing)
    print('\n' + (public_summary(report, scan) if in_public_log() else report))

    if os.getenv('DRY_RUN') == '1':
        print('\nℹ️ DRY_RUN=1，不推送、不寫 Supabase')
        return 0
    sent = send_telegram(report)
    publish_swing_signals(scan, today)
    sniper.save_candidates([{k: v for k, v in c.items() if k != 'plan'} for c in scan['top']])
    publish_macro_report(build_public_report(rules, today, scan), session_type='postmarket_swing', report_date=today)
    # 報告沒送到就讓 workflow 失敗、觸發告警；未設定金鑰（本機測試）不算失敗
    if not sent and os.getenv('TELEGRAM_BOT_TOKEN') and os.getenv('TELEGRAM_CHAT_ID'):
        print('❌ Telegram 推送失敗，標記為失敗')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
