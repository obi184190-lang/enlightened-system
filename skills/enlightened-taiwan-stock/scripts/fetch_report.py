#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 Skill - 讀取 Supabase 上的最新報告與監控訊號（唯讀）

用法：
  python fetch_report.py --mode macro                     # 最新一份《國際台股聯動日報》
  python fetch_report.py --mode macro --session morning   # 指定時段
  python fetch_report.py --mode signals                   # 全部監控股票最新訊號
  python fetch_report.py --mode signals --symbol 2330     # 單一股票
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

import requests

TIMEOUT = 20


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


def build_headers(key: str) -> dict:
    # 新版 sb_publishable_ / sb_secret_ 金鑰不是 JWT，只能放 apikey 標頭；舊版 JWT 需另外帶 Bearer
    headers = {'apikey': key, 'Accept': 'application/json'}
    if not key.startswith(('sb_publishable_', 'sb_secret_')):
        headers['Authorization'] = f'Bearer {key}'
    return headers


def query(table: str, params: dict) -> list:
    url = normalize_supabase_url(os.getenv('SUPABASE_URL'))
    key = (os.getenv('SUPABASE_ANON_KEY') or '').strip()
    if not url or not key:
        sys.exit('錯誤：請設定環境變數 SUPABASE_URL 與 SUPABASE_ANON_KEY')
    if not url.lower().startswith(('http://', 'https://')):
        sys.exit(f'錯誤：{describe_bad_url(url)}')
    try:
        resp = requests.get(f'{url}/rest/v1/{table}', headers=build_headers(key),
                            params=params, timeout=TIMEOUT)
    except requests.RequestException as e:
        sys.exit(f'錯誤：無法連線 Supabase：{e}')
    if resp.status_code != 200:
        sys.exit(f'錯誤：Supabase 回應 {resp.status_code}：{resp.text[:300]}')
    return resp.json()


def fetch_macro(session: str = None) -> list:
    params = {'select': 'report_date,session_type,full_markdown',
              'order': 'report_date.desc', 'limit': '1'}
    if session:
        params['session_type'] = f'eq.{session}'
    rows = query('daily_macro_reports', params)
    for row in rows:
        # 晨間日報在開盤前產出，觀察項目是「今日」；校正生成端的「明日」誤寫。
        if row.get('session_type') == 'morning' and row.get('full_markdown'):
            row['full_markdown'] = row['full_markdown'].replace(
                '明日重點觀察', '今日重點觀察')
    return rows


def fetch_signals(symbol: str = None) -> list:
    params = {'select': '*', 'order': 'confidence.desc.nullslast'}
    if symbol:
        params['stock_code'] = f'eq.{symbol.strip().upper().removesuffix(".TW")}'
    return query('stock_monitor_signals', params)


def _fmt(v, spec=''):
    if v is None:
        return '—'
    try:
        return format(v, spec) if spec else str(v)
    except (TypeError, ValueError):
        return str(v)


def render_signals(rows: list) -> str:
    out = []
    for r in rows:
        conf = r.get('confidence')
        out.append(f"## {r.get('stock_code')} {r.get('stock_name') or ''}".rstrip())
        out.append(f"- 訊號：{_fmt(r.get('signal'))}　信心度：{_fmt(conf, '.1%')}")
        out.append(f"- 價格：{_fmt(r.get('price'), '.2f')}　MA20：{_fmt(r.get('ma20'), '.2f')}"
                   f"　MA50：{_fmt(r.get('ma50'), '.2f')}")
        out.append(f"- RSI：{_fmt(r.get('rsi'), '.1f')}　MACD：{_fmt(r.get('macd_status'))}"
                   f"　量比：{_fmt(r.get('vol_ratio'), '.2f')}")
        fnb = r.get('foreign_net_buy')
        fdd = r.get('foreign_data_date')
        foreign_line = (f"- 外資買賣超：{_fmt(fnb, '+,') + ' 張' if fnb is not None else '—'}"
                        f"　外資資料日期：{_fmt(fdd)}"
                        f"　籌碼評級：{_fmt(r.get('chip_rating'))}")
        if fdd and r.get('data_date') and str(fdd) != str(r.get('data_date')):
            foreign_line += "（外資為較早日期資料，非資料日期當日）"
        out.append(foreign_line)
        if r.get('target_price') is not None or r.get('stop_loss') is not None:
            out.append(f"- 目標價：{_fmt(r.get('target_price'), '.2f')}"
                       f"　止損價：{_fmt(r.get('stop_loss'), '.2f')}")
        out.append(f"- 資料日期：{_fmt(r.get('data_date'))}　更新時間：{_fmt(r.get('updated_at'))}")
        out.append('')
    return '\n'.join(out).rstrip()


def monitored_codes() -> list:
    """全部監控股票代號（排序後），供查無單一股票時列出可查範圍。"""
    rows = query('stock_monitor_signals', {'select': 'stock_code', 'order': 'stock_code.asc'})
    return [str(r['stock_code']) for r in rows if r.get('stock_code')]


def render_not_monitored(symbol: str, codes: list) -> str:
    shown = codes[:30]
    listing = '、'.join(shown)
    if len(codes) > len(shown):
        listing += f'……（共 {len(codes)} 檔）'
    return (f'查無 {symbol} 的監控訊號。{symbol} 目前不在開明體系監控清單中。\n'
            f'目前監控清單代號：{listing if listing else "（清單目前無資料）"}\n'
            '可以改問清單內的股票，或問今日《國際台股聯動日報》重點。')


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
        if args.json:
            print(json.dumps(rows[0], ensure_ascii=False, indent=2))
        else:
            r = rows[0]
            print(f"<!-- report_date={r['report_date']} session_type={r['session_type']} -->")
            print(r['full_markdown'])
        return 0

    rows = fetch_signals(args.symbol)
    if not rows:
        if args.symbol:
            # 正常查詢結果（不在監控清單），不是錯誤：exit 0 讓 agent 照實轉述
            symbol = args.symbol.strip().upper().removesuffix('.TW')
            print(render_not_monitored(symbol, monitored_codes()))
        else:
            print('查無監控訊號資料。可能是當日監控尚未執行（平日 09:07／12:02／16:00 更新），'
                  '或資料表尚無紀錄；請稍後再試。')
        return 0
    print(json.dumps(rows, ensure_ascii=False, indent=2) if args.json else render_signals(rows))
    return 0


if __name__ == '__main__':
    sys.exit(main())
