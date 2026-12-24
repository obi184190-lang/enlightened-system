#!/usr/bin/env python3
"""離線驗證 stock_monitor：用假行情把整條流程跑完，檢查最後送出去的東西。

不需要網路與金鑰。requests 與 yfinance 全部換成假的，所以不會推播、
不會寫 Supabase；就算環境裡有真的金鑰，也會先被蓋掉。
用法（repo 根目錄）：python .claude/skills/verify/check_monitor.py
全部通過回傳 0，有任何一項失敗回傳 1。
"""
import contextlib
import io
import json
import os
import runpy
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / 'scripts'))
os.environ.update({
    'SUPABASE_URL': 'https://verify.invalid', 'SUPABASE_ANON_KEY': 'fake',
    'SUPABASE_SERVICE_ROLE_KEY': 'fake', 'TELEGRAM_BOT_TOKEN': 'fake',
    'TELEGRAM_CHAT_ID': '0', 'STOCKS_OVERRIDE': '',
    'T86_WAIT_DEADLINE': '00:00',  # 不等 T86 公布
})

import pandas as pd  # noqa: E402
import requests  # noqa: E402

TW = timezone(timedelta(hours=8))
CODES = [ln.split(',')[0].strip() for ln in Path('stocks.txt').read_text(encoding='utf-8').splitlines()
         if ln.strip() and not ln.startswith('#')]
NET_SHARES = 3_000_000  # 假外資買超：300 萬股，換算後必須是 3000 張
sent = []               # 攔截到的 POST：(url, json)
state = {'broken': set(), 'telegram_status': 200}


class FakeResponse:
    def __init__(self, status, data=None, text=''):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        return self._data


def fake_get(url, **kw):
    if 'T86' in url:
        fields = ['證券代號', '證券名稱', '外陸資買進股數(不含外資自營商)',
                  '外陸資賣出股數(不含外資自營商)', '外陸資買賣超股數(不含外資自營商)']
        rows = [[c, c, '5,000,000', '2,000,000', f'{NET_SHARES:,}'] for c in CODES]
        return FakeResponse(200, {'fields': fields, 'data': rows})
    if 'supabase' in url or 'verify.invalid' in url:
        return FakeResponse(200, [])
    return FakeResponse(200, {}, '<html>這一頁沒有任何數值</html>')


def fake_post(url, json=None, **kw):
    sent.append((url, json))
    return FakeResponse(state['telegram_status'] if 'telegram' in url else 201, {}, '')


class FakeTicker:
    def __init__(self, symbol):
        self.symbol, self.info = symbol, {}

    def history(self, period='6mo', **kw):
        code = self.symbol.split('.')[0]
        if code in state['broken']:
            return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
        idx = pd.bdate_range(end=datetime.now(TW).date(), periods=120, tz='Asia/Taipei')
        close = [12.34] * 120 if code == 'BDRY' else [100 + i * 0.1 + (i % 5) for i in range(120)]
        return pd.DataFrame({'Open': close, 'High': close, 'Low': close, 'Close': close,
                             'Volume': [1_000_000] * 120}, index=idx)


requests.get, requests.post = fake_get, fake_post
sys.modules['yfinance'] = types.SimpleNamespace(Ticker=FakeTicker)
import time  # noqa: E402
time.sleep = lambda *_: None

import stock_monitor as monitor  # noqa: E402
import market_data_fetcher as fetcher  # noqa: E402

failures = []


def check(name, ok, detail=''):
    print(f"{'✅' if ok else '❌'} {name}" + (f'：{detail}' if detail and not ok else ''))
    if not ok:
        failures.append(name)


def run():
    sent.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        return monitor.main() or []


def posts(part):
    return [body for url, body in sent if part in url]


# 1. 正常情況：清單上每一檔都要走到最後
results = run()
check('清單每一檔都有結果', [r['code'] for r in results] == CODES, f'{len(results)}/{len(CODES)}')
tg = posts('telegram')
text = tg[0]['text'] if tg else ''
check('Telegram 剛好送一則', len(tg) == 1, f'{len(tg)} 則')
check('摘要的檔數正確', f'分析 {len(CODES)}/{len(CODES)} 支' in text)
check('摘要在 4096 字內', 0 < len(text) <= 4096, f'{len(text)} 字')
check('Telegram 沒有帶 parse_mode', bool(tg) and 'parse_mode' not in tg[0])
check('trade_logs 每檔寫一筆', len(posts('trade_logs')) == len(CODES), f"{len(posts('trade_logs'))} 筆")
batches = posts('stock_monitor_signals')
rows = batches[0] if batches else []
check('stock_monitor_signals 每檔一列', len(rows) == len(CODES), f'{len(rows)} 列')
check('外資單位是「張」', bool(rows) and all(r['foreign_net_buy'] == NET_SHARES // 1000 for r in rows))
check('價格是最新收盤', bool(rows) and all(abs(r['price'] - 115.9) < 0.01 for r in rows))
check('信心度在 0 到 1 之間', bool(rows) and all(0 <= r['confidence'] <= 1 for r in rows))
try:
    json.dumps([b for _, b in sent], allow_nan=False)
    clean = True
except ValueError:
    clean = False
check('寫入內容沒有 NaN', clean)

# 2. 缺一檔：其他照跑，並在摘要點名
state['broken'] = {'2330'}
results = run()
text = (posts('telegram') or [{'text': ''}])[0]['text']
check('缺一檔時其餘照跑', len(results) == len(CODES) - 1, f'{len(results)} 檔')
check('缺漏代號寫進摘要', '缺漏 1 支：2330' in text)
state['broken'] = set()

# 3. BDI：網頁上沒有數值時，只能用備援值（12.34 x 100）或回報無數據
with contextlib.redirect_stdout(io.StringIO()):
    bdi = fetcher.BDIFetcher.get_bdi_index()
check('BDI 不是寫死的數字', bdi is None or abs(bdi['value'] - 1234) < 0.01,
      f"網頁沒有數值，卻回傳 {bdi['value'] if bdi else None}")


# 4. 以正式進入點執行，確認出事時 workflow 會變紅、觸發告警
def exit_code():
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            runpy.run_path('scripts/stock_monitor.py', run_name='__main__')
    except SystemExit as e:
        return e.code or 0
    return 0


check('正常時結束碼為 0', exit_code() == 0)
state['broken'] = set(CODES)
check('全部抓不到時結束碼非 0', exit_code() != 0)
state['broken'], state['telegram_status'] = set(), 400
check('Telegram 送不出去時結束碼非 0', exit_code() != 0, '推播失敗，workflow 仍會顯示成功')

print(f"\n{'全部通過' if not failures else f'{len(failures)} 項失敗：' + '、'.join(failures)}")
sys.exit(1 if failures else 0)
