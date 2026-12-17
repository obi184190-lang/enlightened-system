# -*- coding: utf-8 -*-
"""監控擴大測試：stocks.txt、Telegram 摘要瘦身、海選 SWING 列組裝（mock，不需網路）"""

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))

# 本機/CI 未必裝 yfinance、pandas、yaml；被測函式不依賴它們，缺了就 stub
class _StubModule(types.ModuleType):
    """萬用 stub：任何屬性都回傳一個 dummy 類別，讓型別註記（如 pd.DataFrame）能通過。"""
    def __getattr__(self, item):
        cls = type(item, (), {})
        setattr(self, item, cls)
        return cls


for _name in ('yfinance', 'pandas', 'yaml', 'requests'):
    try:
        __import__(_name)
    except ImportError:
        sys.modules[_name] = _StubModule(_name)

import postmarket_swing_report as swing  # noqa: E402
import stock_monitor as monitor  # noqa: E402


def test_stocks_txt_parseable_and_count():
    codes = swing.read_core_codes(str(ROOT / 'stocks.txt'))
    assert len(codes) == 52
    assert {'2330', '2454', '6446', '7769', '1301', '2637', '4938'} <= codes
    # 每行格式 代號,名稱
    for line in (ROOT / 'stocks.txt').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        code, _, name = line.partition(',')
        assert code.strip().isdigit() and name.strip()


def test_telegram_summary_52_stocks_length_controlled():
    results = [{
        'code': f'{1000 + i}', 'name': f'股票{i}',
        'signal': 'BUY' if i % 3 == 0 else 'HOLD',
        'confidence': 0.99 - i * 0.01, 'price': 100.0 + i,
    } for i in range(52)]
    msg = monitor.build_telegram_summary(results, 52, '2026-12-14 09:07:00', 'Phase 5.2.3')
    assert len(msg) <= 3900
    assert '分析 52/52 支' in msg
    assert 'BUY 訊號 18 支' in msg
    assert '信心度前 10 名' in msg
    # BUY 依信心度排序：第一支 BUY（1000）排在第二支（1003）之前
    assert msg.index('1000 股票0') < msg.index('1003 股票3')
    # 不逐支貼完整技術面
    assert '技術面\n' not in msg and '目標價' not in msg


def test_telegram_summary_no_buy():
    results = [{'code': '2330', 'name': '台積電', 'signal': 'HOLD',
                'confidence': 0.3, 'price': 1000.0}]
    msg = monitor.build_telegram_summary(results, 52)
    assert 'BUY 訊號 0 支' in msg and '• 無' in msg


def _hit(code, score, plan=None):
    return {'code': code, 'name': f'股{code}', 'score': score, 'close_price': 50.0,
            'vol_ratio': 1.5, 'chip_net_lots': 123, 'stop_loss_price': 46.0,
            'scan_date': '2026-12-14', 'plan': plan}


def test_swing_rows_skip_core_and_field_mapping():
    hits = [_hit('2330', 90, plan={'trigger': 1100.0}),      # 核心清單，應跳過
            _hit('3368', 85, plan={'trigger': 55.0}),        # 前 5 名有 plan
            _hit('9999', 70)]                                # 無 plan
    rows = swing.build_swing_signal_rows(hits, {'2330'}, '2026-12-14')
    assert [r['stock_code'] for r in rows] == ['3368', '9999']
    r = rows[0]
    assert r['signal'] == 'SWING' and r['confidence'] == 0.85
    assert r['price'] == 50.0 and r['vol_ratio'] == 1.5
    assert r['foreign_net_buy'] == 123
    assert r['target_price'] == 55.0 and r['stop_loss'] == 46.0
    assert r['data_date'] == '2026-12-14'
    assert r['ma20'] is None and r['rsi'] is None and r['macd_status'] is None
    assert rows[1]['target_price'] is None


def test_swing_rows_confidence_clamped():
    rows = swing.build_swing_signal_rows(
        [_hit('1111', 150), _hit('2222', -20)], set(), '2026-12-14')
    assert rows[0]['confidence'] == 1.0
    assert rows[1]['confidence'] == 0.0


def _results(n, buys=2):
    return [{
        'code': f'{1000 + i}', 'name': f'股票{i}',
        'signal': 'BUY' if i < buys else 'HOLD',
        'confidence': 0.9 - i * 0.01, 'price': 100.0 + i,
    } for i in range(n)]


def test_telegram_summary_partial_coverage_flags_missing_codes():
    msg = monitor.build_telegram_summary(
        _results(49), 52, '2026-12-17 12:02:00', 'Phase 5.2.3',
        missing_codes=['2330', '2454', '6446'], rate_limit_detected=None)
    assert '分析 49/52 支' in msg
    assert '⚠️ 覆蓋缺漏：成功 49/52 支，缺漏 3 支：2330, 2454, 6446' in msg
    assert 'Yahoo 限流：未知（無法確認）' in msg
    assert '覆蓋完整' not in msg
    # 既有總覽、BUY 清單與信心度前 10 名仍保留
    assert 'BUY 訊號 2 支' in msg and '信心度前 10 名' in msg


def test_telegram_summary_full_coverage_no_missing():
    msg = monitor.build_telegram_summary(
        _results(52), 52, missing_codes=[], rate_limit_detected=False)
    assert '✅ 覆蓋完整：成功 52/52 支，無缺漏' in msg
    assert 'Yahoo 限流：未偵測到' in msg


def test_telegram_summary_rate_limit_detected():
    msg = monitor.build_telegram_summary(
        _results(50), 52, missing_codes=['2317', '2412'],
        rate_limit_detected=True)
    assert '⚠️ Yahoo 限流：已偵測到' in msg
    assert '缺漏 2 支：2317, 2412' in msg


def test_rate_limit_error_detection():
    assert monitor._is_rate_limit_error(Exception('429 Too Many Requests'))
    assert monitor._is_rate_limit_error(Exception('Rate limit exceeded'))
    assert not monitor._is_rate_limit_error(Exception('No data found'))
