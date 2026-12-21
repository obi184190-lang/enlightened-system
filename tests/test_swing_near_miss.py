import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
if 'yfinance' not in sys.modules:
    try:
        import yfinance  # noqa: F401
    except ImportError:
        sys.modules['yfinance'] = types.ModuleType('yfinance')

import swing_filter


def _result(oks, details=None):
    names = ['低基期', '基本面', '籌碼', '股性']
    details = details or ['距52週高點-30.0%（門檻 -20%~-45%）',
                          'ROE 13.2%（門檻 ≥15%）、FCF +1.0億（門檻 >0）、PE 12.0（門檻 ≤20）',
                          '外資+投信近5日 +100張（門檻 >0張）、買超4天（門檻 ≥3天）',
                          'ATR 3.0%（門檻 ≥2.5%）、5日均量3,000張（門檻 ≥2000張）、股價50.0（門檻 15~500）']
    checks = [{'name': n, 'ok': ok, 'detail': d} for n, ok, d in zip(names, oks, details)]
    return {'passed': all(c['ok'] is not False for c in checks), 'checks': checks,
            'summary': ''}


def test_three_pass_one_fail_is_near_miss():
    failed = swing_filter.near_miss_failed_check(_result([True, False, True, True]))
    assert failed is not None
    assert failed['name'] == '基本面'
    assert 'ROE 13.2%' in failed['detail'] and '門檻 ≥15%' in failed['detail']


def test_all_pass_is_not_near_miss():
    assert swing_filter.near_miss_failed_check(_result([True, True, True, True])) is None


def test_two_fail_is_not_near_miss():
    assert swing_filter.near_miss_failed_check(_result([False, False, True, True])) is None


def test_missing_data_fail_is_not_near_miss():
    details = ['距52週高點-30.0%（門檻 -20%~-45%）', 'ROE無資料、FCF無資料、PE無資料',
               '外資+投信近5日 +100張（門檻 >0張）、買超4天（門檻 ≥3天）',
               'ATR 3.0%（門檻 ≥2.5%）、5日均量3,000張（門檻 ≥2000張）、股價50.0（門檻 15~500）']
    assert swing_filter.near_miss_failed_check(
        _result([True, False, True, True], details)) is None


def test_report_lists_near_miss_without_order_rows():
    import postmarket_swing_report as pm
    rules = types.SimpleNamespace(hard_stop_loss_pct=-0.08, trailing_trigger_pct=0.15,
                                  trailing_drawdown_pct=0.07, max_positions=3,
                                  per_position_budget=233333, lot_size=1000)
    scan = {'scanned': 1998, 'hits': 1, 'top': [], 'swing_top': [],
            'near_misses': [{'code': '1234', 'name': '範例股', 'close_price': 50.0,
                             'failed_layer': '基本面',
                             'failed_detail': 'ROE 13.2%（門檻 ≥15%）、FCF +1.0億（門檻 >0）、PE 12.0（門檻 ≤20）',
                             'filter_summary': '', 'score': 20.0}]}
    report = pm.build_report(rules, '2026-12-21', [], {}, scan, [])
    assert '差一點名單（過三層、差一層，取前 1）' in report
    assert '1234 範例股' in report and '差在基本面：ROE 13.2%（門檻 ≥15%）' in report
    # 差一點只是資訊，不進條件單參數表
    order_section = report.split('券商條件單參數表')[1]
    assert '1234' not in order_section
    assert '無需掛單' in order_section
