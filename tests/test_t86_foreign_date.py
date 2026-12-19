import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

def test_telegram_summary_labels_foreign_date():
    from stock_monitor import build_telegram_summary
    msg = build_telegram_summary(
        [{'code':'2330','name':'台積電','signal':'BUY','confidence':0.6,'price':100.0}],
        1, foreign_data_date='20261217')
    assert '外資資料日期：20261217' in msg

def test_evening_input_labels_stale_foreign():
    import marketing_content_engine as m
    rows=[{'stock_code':'2330','stock_name':'台積電','signal':'BUY','data_date':'2026-12-18',
           'foreign_net_buy_lots':100,'chip_rating':'強勢','rsi':55,'macd_status':'bullish','vol_ratio':1.0}]
    out=m.build_evening_input('2026-12-18',rows,{'total':1,'buy':1},
        {'buy':100,'sell':0,'net':100,'buy_count':1,'sell_count':0},'2026-12-17')
    assert '外資資料日期：2026-12-17' in out and '不可寫成當日外資' in out
    out2=m.build_evening_input('2026-12-18',rows,{'total':1,'buy':1},
        {'buy':100,'sell':0,'net':100,'buy_count':1,'sell_count':0},'2026-12-18')
    assert '與交易日相同' in out2

def test_fetch_t86_date_parses(monkeypatch):
    import market_data_fetcher as f
    class Resp:
        status_code=200
        def json(self):
            return {'fields':['證券代號','外陸資買進股數','外陸資賣出股數','外陸資買賣超股數'],
                    'data':[['2330','2,000,000','1,000,000','1,000,000']]}
    monkeypatch.setattr(f.requests,'get',lambda *a,**k: Resp())
    table=f.ForeignInvestmentFetcher._fetch_t86_date('20261218',{})
    assert table['2330']['net']==1000
