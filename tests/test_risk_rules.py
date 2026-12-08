# -*- coding: utf-8 -*-
"""Phase 1 風控憲法測試：重點驗證 -8% 硬停損"""

import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import risk_rules as rr  # noqa: E402


@pytest.fixture
def rules():
    return rr.load_rules()


def base_config():
    return yaml.safe_load((rr.DEFAULT_RULES_PATH).read_text(encoding='utf-8'))


# ---------------- 載入設定 ----------------

def test_loads_constitution_defaults(rules):
    assert rules.total_capital == 1_000_000
    assert rules.core_pool_ratio == 0.70
    assert rules.max_positions == 3
    assert rules.per_position_budget == 233_333
    assert rules.hard_stop_loss_pct == -0.08
    assert rules.trailing_trigger_pct == 0.15
    assert rules.trailing_drawdown_pct == 0.07
    assert not rules.allow_margin and not rules.allow_day_trade and not rules.allow_short


@pytest.mark.parametrize('flag', ['allow_margin', 'allow_short', 'allow_day_trade'])
def test_rejects_margin_short_daytrade(flag):
    cfg = base_config()
    cfg['account'][flag] = True
    with pytest.raises(rr.RiskRuleError):
        rr.parse_rules(cfg)


@pytest.mark.parametrize('pct', [-0.15, -0.20, -0.01, 0.0])
def test_rejects_stop_loss_outside_limits(pct):
    cfg = base_config()
    cfg['exit']['hard_stop_loss_pct'] = pct
    with pytest.raises(rr.RiskRuleError):
        rr.parse_rules(cfg)


def test_missing_key_rejected():
    cfg = base_config()
    del cfg['exit']['hard_stop_loss_pct']
    with pytest.raises(rr.RiskRuleError):
        rr.parse_rules(cfg)


def test_env_path_override(tmp_path, monkeypatch):
    cfg = base_config()
    cfg['exit']['hard_stop_loss_pct'] = -0.06
    p = tmp_path / 'r.yaml'
    p.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    monkeypatch.setenv('RISK_RULES_PATH', str(p))
    assert rr.load_rules().hard_stop_loss_pct == -0.06


# ---------------- -8% 硬停損 ----------------

@pytest.mark.parametrize('entry,expected', [
    (100, 92.00), (50, 46.00), (233.5, 215.0), (1000, 920.00),
])
def test_stop_loss_price_is_minus_8pct(rules, entry, expected):
    assert rules.stop_loss_price(entry) == pytest.approx(expected)


def test_stop_price_never_loses_more_than_8pct(rules):
    # 掃過各升降單位區間：停損價取整後，實際虧損都不超過 -8%，且離 -8% 不到一個跳動單位
    for i in range(500, 200000, 37):
        entry = i / 100
        stop = rules.stop_loss_price(entry)
        assert stop / entry - 1 >= -0.08 - 1e-9, entry
        assert stop - entry * 0.92 < rr.tick_size(stop) + 1e-9, entry


def test_exactly_minus_8pct_triggers_stop(rules):
    st = rr.evaluate_position(rules, 100, 92.0)
    assert st.action == rr.STOP_LOSS


def test_below_minus_8pct_triggers_stop(rules):
    assert rr.evaluate_position(rules, 100, 85.0).action == rr.STOP_LOSS


def test_minus_7_99pct_holds(rules):
    st = rr.evaluate_position(rules, 100, 92.01)
    assert st.action == rr.HOLD
    assert st.effective_stop_price == 92.0


def test_stop_loss_has_priority_over_trailing(rules):
    # 曾漲到 +20% 後崩到 -9%：仍標為硬停損
    assert rr.evaluate_position(rules, 100, 91.0, peak_price=120).action == rr.STOP_LOSS


# ---------------- 移動停利 ----------------

def test_trailing_not_active_below_15pct(rules):
    st = rr.evaluate_position(rules, 100, 110, peak_price=114.9)
    assert not st.trailing_active
    assert st.action == rr.HOLD
    assert st.trailing_trigger_price == 115.0


def test_trailing_activates_at_15pct(rules):
    st = rr.evaluate_position(rules, 100, 115, peak_price=115)
    assert st.trailing_active
    assert st.trailing_stop_price == pytest.approx(107.0)   # 106.95 往上取到 0.5 跳動單位
    assert st.effective_stop_price == pytest.approx(107.0)
    assert st.action == rr.HOLD


def test_trailing_exit_on_7pct_drawdown_from_peak(rules):
    st = rr.evaluate_position(rules, 100, 112.0, peak_price=120)  # 120 × 0.93 = 111.6 → 取到 112.0
    assert st.action == rr.TRAIL_EXIT


def test_trailing_holds_above_drawdown(rules):
    assert rr.evaluate_position(rules, 100, 112.5, peak_price=120).action == rr.HOLD


# ---------------- 部位大小與違規 ----------------

def test_suggested_shares_whole_lots_within_budget(rules):
    assert rules.suggested_shares(100) == 2000      # 233,333 / 100,000 → 2 張
    assert rules.suggested_shares(233) == 1000
    assert rules.suggested_shares(234) == 0          # 一張 234,000 > 預算


def test_buy_signal_over_budget_flagged(rules):
    plan = rr.buy_signal_check(rules, 1000)
    assert plan['shares'] == 0
    assert plan['violations']
    assert plan['stop_loss_price'] == 920.0


def test_allocate_buy_slots_caps_at_max_positions(rules):
    res = rr.allocate_buy_slots(rules, ['A', 'B', 'C', 'D'], held_codes=['X'])
    assert res['A'] is None and res['B'] is None
    assert res['C'] and res['D']  # 已持有 1 檔，只剩 2 個名額


def test_allocate_skips_already_held(rules):
    res = rr.allocate_buy_slots(rules, ['X', 'A'], held_codes=['X'])
    assert res['X'] and res['A'] is None


def test_position_violations(rules):
    positions = [
        rr.Position('1111', 100, 2000, margin=True),
        rr.Position('2222', 300, 1000),            # 300,000 > 預算
        rr.Position('3333', 50, 1000),
        rr.Position('4444', 50, 1000),
    ]
    v = rr.position_violations(rules, positions)
    assert '融資' in v['1111'][0]
    assert '預算' in v['2222'][0]
    assert '3333' not in v
    assert any('超過上限' in s for s in v['_portfolio'])


def test_load_positions(tmp_path):
    p = tmp_path / 'positions.yaml'
    p.write_text(
        'positions:\n  - code: "2330"\n    entry_price: 1000\n    shares: 1000\n    entry_date: 2026-12-01\n',
        encoding='utf-8')
    pos = rr.load_positions(p)
    assert pos[0].code == '2330' and pos[0].entry_date == date(2026, 12, 1)
    assert rr.load_positions(tmp_path / 'missing.yaml') == []


def test_repo_positions_file_is_valid():
    assert isinstance(rr.load_positions(), list)


def test_buy_plan_message_mentions_minus_8(rules):
    text = rr.format_buy_plan(rules, rr.buy_signal_check(rules, 100))
    assert '92.00' in text and '-8%' in text and '建議 2 張' in text
