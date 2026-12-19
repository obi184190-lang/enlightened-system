#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - Supabase 寫入模組

把報告與監控訊號寫入 Supabase（PostgREST）：
  - daily_macro_reports   ：《國際台股聯動日報》完整 Markdown
  - stock_monitor_signals ：《股票監控摘要》各檔最新數據（以 stock_code upsert）

環境變數：
  SUPABASE_URL               例如 https://xxxx.supabase.co
  SUPABASE_SERVICE_ROLE_KEY  新版 sb_secret_... 或舊版 service_role JWT（eyJ...）

寫入失敗只會記錄警告並回傳 False，不丟例外，避免拖垮原本的報告／推播流程。
"""

import os
import re
import logging
from datetime import date, datetime, timezone, timedelta
from typing import Dict, Iterable, List, Optional, Union

import requests

logger = logging.getLogger(__name__)

TW_TZ = timezone(timedelta(hours=8))
TIMEOUT = 20

MACRO_TABLE = 'daily_macro_reports'
SIGNALS_TABLE = 'stock_monitor_signals'

SIGNAL_COLUMNS = (
    'stock_code', 'stock_name', 'signal', 'confidence', 'price', 'ma20', 'ma50',
    'rsi', 'macd_status', 'vol_ratio', 'foreign_net_buy', 'chip_rating',
    'data_date', 'foreign_data_date', 'target_price', 'stop_loss', 'updated_at',
)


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


def build_headers(key: str) -> Dict[str, str]:
    """
    依金鑰格式組出 Supabase 標頭。
    - 新版金鑰（sb_secret_ / sb_publishable_）不是 JWT，只能放在 apikey 標頭；
      放進 Authorization: Bearer 會被閘道拒絕。
    - 舊版 JWT 金鑰（service_role / anon）需同時放 apikey 與 Authorization: Bearer。
    """
    headers = {'apikey': key, 'Content-Type': 'application/json'}
    if not key.startswith(('sb_secret_', 'sb_publishable_')):
        headers['Authorization'] = f'Bearer {key}'
    return headers


def _config() -> Optional[tuple]:
    url = normalize_supabase_url(os.getenv('SUPABASE_URL'))
    key = (os.getenv('SUPABASE_SERVICE_ROLE_KEY') or '').strip()
    if not url or not key:
        logger.warning('⚠️ 未設定 SUPABASE_URL 或 SUPABASE_SERVICE_ROLE_KEY，略過 Supabase 寫入')
        return None
    if not url.lower().startswith(('http://', 'https://')):
        logger.warning(f'⚠️ {describe_bad_url(url)}，略過 Supabase 寫入')
        return None
    return url, key


def _post(table: str, rows: Union[Dict, List[Dict]], prefer: str,
          on_conflict: Optional[str] = None) -> requests.Response:
    url, key = _config()
    headers = build_headers(key)
    headers['Prefer'] = prefer
    params = {'on_conflict': on_conflict} if on_conflict else None
    return requests.post(f'{url}/rest/v1/{table}', headers=headers, params=params,
                         json=rows, timeout=TIMEOUT)


def _iso_date(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime('%Y-%m-%d')
    s = str(value).strip()
    if len(s) == 8 and s.isdigit():  # TWSE 格式 20261204
        return f'{s[:4]}-{s[4:6]}-{s[6:]}'
    return s[:10]


def publish_macro_report(full_markdown: str, session_type: str = 'morning',
                         report_date=None) -> bool:
    """
    寫入一份完整（未截斷）的日報 Markdown 到 daily_macro_reports。
    同一天同一時段重跑時覆蓋舊資料（需 report_date+session_type 唯一索引）；
    若資料表沒有該唯一索引，自動退回一般 insert。
    """
    if not _config():
        return False
    if not full_markdown or not full_markdown.strip():
        logger.warning('⚠️ 報告內容為空，略過 Supabase 寫入')
        return False
    if session_type == 'morning':
        # 晨間日報在開盤前產出，觀察項目是「今日」；校正生成端的「明日」誤寫。
        # 盤後波段（postmarket_swing）的「明日波段觀察清單」是正確用詞，不動。
        full_markdown = full_markdown.replace('明日重點觀察', '今日重點觀察')

    row = {
        'report_date': _iso_date(report_date) or datetime.now(TW_TZ).strftime('%Y-%m-%d'),
        'session_type': session_type,
        'full_markdown': full_markdown,
    }
    try:
        resp = _post(MACRO_TABLE, row, 'resolution=merge-duplicates,return=minimal',
                     on_conflict='report_date,session_type')
        if resp.status_code == 400 and '42P10' in resp.text:
            # 沒有 (report_date, session_type) 唯一索引 → 一般 insert
            resp = _post(MACRO_TABLE, row, 'return=minimal')
        if resp.status_code in (200, 201, 204):
            logger.info(f"✅ 日報已寫入 Supabase {MACRO_TABLE}"
                        f"（{row['report_date']} {session_type}，{len(full_markdown)} 字）")
            return True
        logger.warning(f'⚠️ Supabase 日報寫入失敗: {resp.status_code} {resp.text[:300]}')
    except Exception as e:
        logger.warning(f'⚠️ Supabase 日報寫入錯誤: {e}')
    return False


def upsert_stock_signals(signals: Iterable[Dict]) -> bool:
    """
    以 stock_code 為衝突鍵，把各檔最新數據 upsert 到 stock_monitor_signals。
    只送出 SIGNAL_COLUMNS 內的欄位；未提供 updated_at 時自動補上現在時間。
    """
    if not _config():
        return False

    now = datetime.now(TW_TZ).isoformat()
    rows = []
    for s in signals:
        row = {c: s.get(c) for c in SIGNAL_COLUMNS}
        if not row['stock_code']:
            continue
        row['stock_code'] = str(row['stock_code'])
        row['data_date'] = _iso_date(row['data_date'])
        row['foreign_data_date'] = _iso_date(row.get('foreign_data_date'))
        row['updated_at'] = row['updated_at'] or now
        rows.append(row)

    if not rows:
        logger.warning('⚠️ 沒有可寫入的股票訊號')
        return False

    try:
        resp = _post(SIGNALS_TABLE, rows, 'resolution=merge-duplicates,return=minimal',
                     on_conflict='stock_code')
        if resp.status_code == 400 and ('PGRST204' in resp.text or '42703' in resp.text):
            # foreign_data_date 欄位尚未建（需在 Supabase 執行 schema.sql 的 alter）：
            # 先拿掉該欄位重送，不讓整批訊號寫入失敗。
            logger.warning('⚠️ stock_monitor_signals 缺 foreign_data_date 欄位，'
                           '請執行 supabase/schema.sql 的 alter table；本次先不寫該欄位')
            for r in rows:
                r.pop('foreign_data_date', None)
            resp = _post(SIGNALS_TABLE, rows, 'resolution=merge-duplicates,return=minimal',
                         on_conflict='stock_code')
        if resp.status_code in (200, 201, 204):
            logger.info(f'✅ {len(rows)} 檔訊號已 upsert 到 Supabase {SIGNALS_TABLE}')
            return True
        logger.warning(f'⚠️ Supabase 訊號寫入失敗: {resp.status_code} {resp.text[:300]}')
    except Exception as e:
        logger.warning(f'⚠️ Supabase 訊號寫入錯誤: {e}')
    return False


def delete_stock_signals_by_signal(signal: str) -> bool:
    """
    刪除 stock_monitor_signals 中指定 signal 的所有列（例如清掉上一批海選 SWING，
    避免過期海選股一直留在表裡）。失敗只警告、不丟例外。
    """
    cfg = _config()
    if not cfg:
        return False
    url, key = cfg
    try:
        resp = requests.delete(f'{url}/rest/v1/{SIGNALS_TABLE}',
                               headers=build_headers(key),
                               params={'signal': f'eq.{signal}'}, timeout=TIMEOUT)
        if resp.status_code in (200, 204):
            logger.info(f'✅ 已刪除 {SIGNALS_TABLE} 中 signal={signal} 的舊列')
            return True
        logger.warning(f'⚠️ Supabase 刪除 signal={signal} 失敗: {resp.status_code} {resp.text[:300]}')
    except Exception as e:
        logger.warning(f'⚠️ Supabase 刪除 signal={signal} 錯誤: {e}')
    return False
