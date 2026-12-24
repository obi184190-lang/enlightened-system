# -*- coding: utf-8 -*-
"""推播失敗要告警、公開 log 不得出現持股、BDI 不得寫死（mock，不需網路）"""

import types

import pandas as pd
import pytest

from test_monitor_expansion import monitor, swing
import market_data_fetcher


@pytest.fixture
def warroom(monkeypatch):
    """一檔持股 9999、成本 123.45；回傳攔截到的 Telegram 內容。"""
    hist = pd.DataFrame({c: [130.0] * 30 for c in ('Open', 'High', 'Low', 'Close')} | {'Volume': [1] * 30},
                        index=pd.bdate_range('2026-11-01', periods=30))
    pos = swing.rr.Position(code='9999', name='測試持股', entry_price=123.45, shares=1000, entry_date=None)

    def fetch(code, period=None):
        if code == '9999':
            print('9999 日線抓取失敗')  # 模擬抓價過程帶出代號的訊息
        return None, hist
    sent = []
    monkeypatch.setattr(swing, 'load_positions', lambda: [pos])
    monkeypatch.setattr(swing.swing_filter, 'fetch_history', fetch)
    monkeypatch.setattr(swing, 'scan_market', lambda *a: {
        'scanned': 1, 'hits': 0, 'top': [], 'swing_top': [], 'near_misses': []})
    for name in ('publish_swing_signals', 'publish_macro_report'):
        monkeypatch.setattr(swing, name, lambda *a, **k: True)
    monkeypatch.setattr(swing.sniper, 'save_candidates', lambda rows: None)
    monkeypatch.setattr(swing, 'send_telegram', lambda text: sent.append(text) or True)
    monkeypatch.setenv('FORCE_RUN', '1')
    monkeypatch.delenv('DRY_RUN', raising=False)
    return sent


@pytest.mark.parametrize('dry_run', ['', '1'])
def test_actions_log_hides_holdings(warroom, monkeypatch, capsys, dry_run):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('DRY_RUN', dry_run)
    assert swing.main() == 0
    log = capsys.readouterr()
    for secret in ('9999', '測試持股', '123.45', '每檔預算'):
        assert secret not in log.out + log.err
    if not dry_run:
        assert '9999' in warroom[0] and '123.45' in warroom[0]  # Telegram 仍是完整報告


def test_local_run_prints_full_report(warroom, monkeypatch, capsys):
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    assert swing.main() == 0
    assert '123.45' in capsys.readouterr().out


def test_warroom_fails_when_telegram_fails(warroom, monkeypatch):
    monkeypatch.setattr(swing, 'send_telegram', lambda text: False)
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'x')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '0')
    assert swing.main() == 1
    monkeypatch.delenv('TELEGRAM_BOT_TOKEN')
    assert swing.main() == 0  # 沒設定金鑰是本機測試，不算失敗


def test_monitor_flags_telegram_failure_without_leaking_token(monkeypatch, capsys):
    monkeypatch.setattr(monitor, 'TELEGRAM_BOT_TOKEN', 'SECRET')
    monkeypatch.setattr(monitor, 'TELEGRAM_CHAT_ID', '0')
    monkeypatch.setitem(monitor.NOTIFY_STATUS, 'failed', False)

    def boom(url, **kw):
        raise RuntimeError(url)
    monkeypatch.setattr(monitor.requests, 'post', boom, raising=False)
    assert monitor.send_telegram_notification('x') is False
    assert monitor.NOTIFY_STATUS['failed'] is True
    assert 'SECRET' not in capsys.readouterr().out


def test_bdi_is_none_when_source_has_no_data(monkeypatch):
    monkeypatch.setitem(__import__('sys').modules, 'yfinance', types.SimpleNamespace(
        Ticker=lambda s: types.SimpleNamespace(history=lambda period: pd.DataFrame({'Close': []}))))
    assert market_data_fetcher.BDIFetcher.get_bdi_index() is None


def test_supabase_copy_hides_holdings_and_capital(warroom, monkeypatch):
    saved = []
    plan = {'trigger': 52.0, 'limit': 52.1, 'gap_pct': 0.04, 'stop_loss_price': 47.85,
            'trailing_trigger_price': 59.8, 'shares': 4000, 'est_cost': 208400}
    hit = {'code': '1234', 'name': '範例股', 'close_price': 50.0, 'score': 80, 'chip_net_lots': 5,
           'roe_pct': 20, 'pe': 10, 'drawdown_52w_pct': -30, 'atr_pct': 3, 'plan': plan}
    monkeypatch.setattr(swing, 'scan_market', lambda *a: {
        'scanned': 1, 'hits': 1, 'top': [hit], 'swing_top': [], 'near_misses': []})
    monkeypatch.setattr(swing, 'publish_macro_report', lambda text, **k: saved.append(text))
    assert swing.main() == 0
    assert '1234 範例股' in saved[0] and '觸價 52' in saved[0]
    for secret in ('9999', '測試持股', '123.45', '持股', '預算', '208,400', '4 張', '可新增'):
        assert secret not in saved[0]
    assert '4 張（約 208,400 元）' in warroom[0]  # Telegram 仍有張數與金額
