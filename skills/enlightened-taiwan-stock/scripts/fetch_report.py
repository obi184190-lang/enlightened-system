#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 Skill - 讀取 Supabase 上的最新報告與監控訊號（唯讀）

用法：
  python fetch_report.py --mode macro                     # 最新一份《國際台股聯動日報》
  python fetch_report.py --mode macro --session morning   # 指定時段
  python fetch_report.py --mode signals                   # 全部監控股票最新訊號
  python fetch_report.py --mode signals --symbol 2330     # 單一股票（也可用中文名稱，如 台積電）
  加上 --json 輸出原始 JSON

環境變數：
  SUPABASE_URL       例如 https://xxxx.supabase.co
  SUPABASE_ANON_KEY  新版 sb_publishable_... 或舊版 anon JWT（eyJ...）
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone

import requests

TIMEOUT = 20
TW_TZ = timezone(timedelta(hours=8))
WEEKDAYS = '一二三四五六日'
# 開盤前（台北 09:00 以前）當天的資料還沒產生，最新應為前一個交易日
MARKET_OPEN = time(9, 0)
MARKET_CLOSE = time(13, 30)


def normalize_supabase_url(raw: str) -> str:
    """
    容錯處理 SUPABASE_URL，最後一律回傳 https://<專案>.supabase.co 這類 API 網址：
    - 去掉空白、引號、不可見字元與誤貼的「SUPABASE_URL=」前綴
    - 沒有 scheme 時補 https://；只填專案 ID 時補成 https://<id>.supabase.co
    - 誤貼資料庫連線字串（postgresql://...@db.<id>.supabase.co 或 pooler 的 postgres.<id>）時取出專案 ID
    - 去掉誤貼的 /rest/v1
    """
    url = ''.join(ch for ch in (raw or '') if ch.isprintable()).strip().strip('"\'').strip()
    url = re.sub(r'^(export\s+)?SUPABASE_URL\s*=\s*', '', url).strip('"\'').strip()
    if not url:
        return ''
    if '://' in url and not url.lower().startswith(('http://', 'https://')):
        m = (re.search(r'(?:^|[@./])(?:db\.)?([a-z0-9]{20})\.supabase\.co', url)
             or re.search(r'postgres\.([a-z0-9]{20})[:@]', url))
        if m:
            return f'https://{m.group(1)}.supabase.co'
        return url  # 無法辨識，交給呼叫端回報格式錯誤
    if '://' not in url:
        url = f'https://{url}' if '.' in url else f'https://{url}.supabase.co'
    url = url.rstrip('/')
    if url.endswith('/rest/v1'):
        url = url[:-len('/rest/v1')]
    return url.rstrip('/')


def describe_bad_url(url: str) -> str:
    """不洩漏內容的格式提示：只顯示 scheme 與長度。"""
    scheme = url.split('://', 1)[0][:15] if '://' in url else '(無)'
    return f"SUPABASE_URL 格式不正確（開頭 scheme: {scheme!r}，長度 {len(url)}），應為 https://<專案ID>.supabase.co"


def _looks_like_jwt(key: str) -> bool:
    parts = key.split('.')
    return key.startswith('eyJ') and len(parts) == 3 and all(parts)


def build_headers(key: str) -> dict:
    # 只有舊版 anon JWT（eyJ...）才另外帶 Authorization: Bearer。
    # 新版 sb_publishable_ 金鑰不是 JWT，放進 Bearer 會被 Supabase 拒絕；
    # 在 Capafy 執行時環境變數拿到的是代管佔位值，由平台代理換成真正金鑰，
    # 因此也只能放 apikey 標頭，不能依開頭判斷成 JWT。
    headers = {'apikey': key, 'Accept': 'application/json'}
    if _looks_like_jwt(key):
        headers['Authorization'] = f'Bearer {key}'
    return headers


def describe_key_kind(key: str) -> str:
    # 只回報金鑰「類型」，不輸出任何金鑰內容，方便排查平台是否給了佔位值
    if key.startswith('sb_publishable_'):
        return 'publishable 金鑰'
    if key.startswith('sb_secret_'):
        return 'secret 金鑰（不應出現在此）'
    if _looks_like_jwt(key):
        return '舊版 JWT 金鑰'
    return '非 Supabase 格式（可能是平台佔位值，請改用容器注入環境變數）'


# 專案網址是公開資訊（不是金鑰）；環境變數缺漏或打錯時用這個
DEFAULT_SUPABASE_URL = 'https://ejxemwuxkcqtsubzggxm.supabase.co'


def query(table: str, params: dict) -> list:
    url = normalize_supabase_url(os.getenv('SUPABASE_URL')) or DEFAULT_SUPABASE_URL
    key = (os.getenv('SUPABASE_ANON_KEY') or '').strip()
    if not key:
        sys.exit('錯誤：請設定環境變數 SUPABASE_ANON_KEY')
    if not url.lower().startswith(('http://', 'https://')):
        url = DEFAULT_SUPABASE_URL
    candidates = [url] if url == DEFAULT_SUPABASE_URL else [url, DEFAULT_SUPABASE_URL]
    resp, last_err = None, None
    for base in candidates:
        try:
            resp = requests.get(f'{base}/rest/v1/{table}', headers=build_headers(key),
                                params=params, timeout=TIMEOUT)
            break
        except requests.RequestException as e:
            last_err = e
    if resp is None:
        sys.exit(f'錯誤：無法連線 Supabase：{last_err}')
    if resp.status_code != 200:
        hint = f'（金鑰類型：{describe_key_kind(key)}）' if resp.status_code in (401, 403) else ''
        sys.exit(f'錯誤：Supabase 回應 {resp.status_code}{hint}：{resp.text[:300]}')
    return resp.json()


def fetch_macro(session: str = None) -> list:
    params = {'select': 'report_date,session_type,full_markdown',
              'order': 'report_date.desc', 'limit': '1'}
    if session:
        params['session_type'] = f'eq.{session}'
    return query('daily_macro_reports', params)


def normalize_symbol(symbol: str) -> str:
    s = (symbol or '').strip().upper()
    for suffix in ('.TWO', '.TW'):
        s = s.removesuffix(suffix)
    return s


def fetch_signals(symbol: str = None) -> list:
    params = {'select': '*', 'order': 'confidence.desc.nullslast'}
    if symbol:
        s = normalize_symbol(symbol)
        if re.fullmatch(r'[0-9A-Z]{4,6}', s):
            params['stock_code'] = f'eq.{s}'
        else:  # 用中文名稱查，例如「台積電」；去掉會干擾查詢語法的符號
            name = re.sub(r'[^\w-]', '', s)
            if not name:
                return []
            params['stock_name'] = f'ilike.*{name}*'
    return query('stock_monitor_signals', params)


def fetch_watchlist() -> list:
    return query('stock_monitor_signals',
                 {'select': 'stock_code,stock_name', 'order': 'stock_code.asc'})


def render_not_found(symbol: str, watchlist: list) -> str:
    lines = [f'查無「{symbol}」：目前雙引擎監控池尚未收錄該檔標的。']
    if watchlist:
        lines.append('目前支援查詢的監控股票：')
        lines += [f"- {w.get('stock_code')} {w.get('stock_name') or ''}".rstrip() for w in watchlist]
        lines.append('可以改問上面任一檔，或輸入「全部訊號」查看整體排行。')
    else:
        lines.append('監控池目前沒有任何資料，可能是系統尚未完成首次更新。')
    return '\n'.join(lines)


def _fmt(v, spec=''):
    if v is None:
        return '—'
    try:
        return format(v, spec) if spec else str(v)
    except (TypeError, ValueError):
        return str(v)


def now_tw() -> datetime:
    return datetime.now(TW_TZ)


def _to_date(v):
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _parse_iso(v):
    """解析 ISO 時間；相容 Python 3.10（小數秒補齊為 6 位、Z 轉 +00:00）。"""
    s = str(v).strip().replace('Z', '+00:00').replace(' ', 'T', 1)
    m = re.match(r'^(.*T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$', s)
    if m:
        frac = (m.group(2) or '')[:6]
        s = m.group(1) + ('.' + frac.ljust(6, '0') if frac else '') + m.group(3)
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _to_tw_dt(v):
    """把 ISO 時間轉成台北時區 datetime；無法解析回傳 None。"""
    if not v:
        return None
    dt = _parse_iso(v)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TW_TZ)
    return dt.astimezone(TW_TZ)


def _fmt_ts(v) -> str:
    """把 ISO 時間轉成台北時間 YYYY-MM-DD HH:MM；無法解析就原樣輸出。"""
    if not v:
        return '—'
    try:
        dt = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except ValueError:
        return str(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TW_TZ)
    return dt.astimezone(TW_TZ).strftime('%Y-%m-%d %H:%M')


def expected_trading_day(now: datetime) -> date:
    """依星期推算「最新資料應屬於哪個交易日」：週末與開盤前回推到前一個平日。
    無法得知國定假日，所以假日時只能提示「可能為休市」。"""
    d = now.date()
    if now.timetz().replace(tzinfo=None) < MARKET_OPEN:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def previous_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def freshness_note(data_day, now: datetime, label: str, last_update=None) -> str:
    """回傳放在回覆開頭的「資料基準」說明。
    last_update（台北時間 datetime）早於收盤時間且為今天時，標示為盤中資料。"""
    if data_day is None:
        return f'資料基準：{label}不明，請提醒使用者無法確認資料時間。'
    head = f'資料基準：{label} {data_day.isoformat()}（週{WEEKDAYS[data_day.weekday()]}）'
    today = now.date()
    expected = expected_trading_day(now)
    if data_day >= expected:
        if today.weekday() >= 5:
            return (f'{head}。今天是週{WEEKDAYS[today.weekday()]}，台股休市，'
                    f'以下為前一交易日的最終資料。')
        if data_day < today:
            return f'{head}。今天尚未開盤，以下為前一交易日的最終資料。'
        if (last_update is not None and last_update.date() == today
                and last_update.timetz().replace(tzinfo=None) < MARKET_CLOSE):
            return (f'{head}，為今日盤中資料（截至 {last_update.strftime("%H:%M")}），'
                    f'尚非收盤結果；收盤後約 16:00 會更新為當日最終訊號。')
        return f'{head}，為最新交易日資料。'
    if data_day == previous_weekday(expected):
        return (f'{head}。最新一個交易日 {expected.isoformat()} 的資料尚未產生，'
                f'可能是國定假日休市或排程尚未執行，以下為前一交易日的最終資料。')
    return (f'{head}。注意：資料已落後最新交易日 {expected.isoformat()}，'
            f'可能是連續假期或系統尚未更新，請提醒使用者資料可能過時。')


MACD_LABELS = {
    'golden_cross': '黃金交叉',
    'dead_cross': '死亡交叉',
    'bullish': '多頭',
    'bearish': '空頭',
}


def _macd_label(v) -> str:
    if v is None or v == '':
        return '—'
    return MACD_LABELS.get(str(v), str(v))


def _rsi_label(v) -> str:
    """RSI 標準判讀：≥70 超買、≤30 超賣，其餘只寫數值。"""
    if v is None:
        return '—'
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if x >= 70:
        return f'{x:.1f}（超買區）'
    if x <= 30:
        return f'{x:.1f}（超賣區）'
    return f'{x:.1f}'


def render_signals(rows: list) -> str:
    out = []
    for r in rows:
        conf = r.get('confidence')
        out.append(f"## {r.get('stock_code')} {r.get('stock_name') or ''}".rstrip())
        out.append(f"- 訊號：{_fmt(r.get('signal'))}　信心度：{_fmt(conf, '.1%')}")
        out.append(f"- 價格：{_fmt(r.get('price'), '.2f')}　MA20：{_fmt(r.get('ma20'), '.2f')}"
                   f"　MA50：{_fmt(r.get('ma50'), '.2f')}")
        out.append(f"- RSI：{_rsi_label(r.get('rsi'))}　MACD：{_macd_label(r.get('macd_status'))}"
                   f"　量比：{_fmt(r.get('vol_ratio'), '.2f')}")
        fnb = r.get('foreign_net_buy')
        out.append(f"- 外資買賣超：{_fmt(fnb, '+,') + ' 張' if fnb is not None else '—'}"
                   f"　籌碼評級：{_fmt(r.get('chip_rating'))}")
        if r.get('target_price') is not None or r.get('stop_loss') is not None:
            out.append(f"- 目標價：{_fmt(r.get('target_price'), '.2f')}"
                       f"　止損價：{_fmt(r.get('stop_loss'), '.2f')}")
        out.append(f"- 資料日期：{_fmt(r.get('data_date'))}　更新時間（台北）：{_fmt_ts(r.get('updated_at'))}")
        out.append('')
    return '\n'.join(out).rstrip()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description='讀取開明體系 Supabase 最新報告／訊號')
    p.add_argument('--mode', required=True, choices=['macro', 'signals'])
    p.add_argument('--symbol', help='股票代號，例如 2330（僅 signals 模式）')
    p.add_argument('--session', help='日報時段，例如 morning（僅 macro 模式）')
    p.add_argument('--json', action='store_true', help='輸出原始 JSON')
    args = p.parse_args(argv)

    if args.mode == 'macro':
        rows = fetch_macro(args.session)
        if not rows:
            print('查無日報資料。可能是當日日報尚未產出（平日約 06:15 更新），'
                  '或資料表尚無紀錄；請稍後再試，或先詢問監控股票訊號。')
            return 0
        r = rows[0]
        if args.json:
            print(json.dumps(r, ensure_ascii=False, indent=2))
        else:
            print(freshness_note(_to_date(r.get('report_date')), now_tw(), '日報日期'))
            print(f"<!-- report_date={r['report_date']} session_type={r['session_type']} -->")
            print(r['full_markdown'])
        return 0

    rows = fetch_signals(args.symbol)
    if not rows:
        if args.symbol:
            # 不在監控池：不報錯，列出可查詢的股票引導使用者
            print(render_not_found(args.symbol, fetch_watchlist()))
            return 0
        print('查無監控訊號資料。可能是當日監控尚未執行（平日 09:07／12:02／16:00 更新），'
              '或資料表尚無紀錄；請稍後再試。')
        return 0
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    latest = max((d for d in (_to_date(r.get('data_date')) for r in rows) if d), default=None)
    last_update = max((d for d in (_to_tw_dt(r.get('updated_at')) for r in rows) if d), default=None)
    print(freshness_note(latest, now_tw(), '資料日期', last_update))
    if last_update:
        print(f'最後更新：{last_update.strftime("%Y-%m-%d %H:%M")}（台北時間）')
    print()
    print(render_signals(rows))
    return 0


if __name__ == '__main__':
    sys.exit(main())
