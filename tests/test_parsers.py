"""Parsers for NSE / BSE / Angel One payload shapes (shapes taken from the
maintained nsepython, nselib, bse and smartapi-python libraries)."""
from datetime import datetime

from backend.services.market_data.angelone import AngelOneProvider
from backend.services.market_data.nse_public import (
    norm_index_name, parse_all_indices, parse_bhavcopy, parse_bse_header, parse_bse_sensex,
    parse_history_csv, parse_stocks_traded, parse_symbol_data,
)

NOW = datetime(2026, 12, 17, 9, 0)


def test_symbol_data():
    payload = {"equityResponse": [{
        "metaData": {"symbol": "RELIANCE", "companyName": "Reliance Industries Limited", "isinCode": "INE002A01018",
                     "open": 1440.0, "dayHigh": 1462.0, "dayLow": 1436.1, "previousClose": 1445.3,
                     "closePrice": 0, "change": 6.7, "pChange": 0.46, "averagePrice": 1450.2},
        "orderBook": {"lastPrice": 1452.0},
        "priceInfo": {"yearHigh": 1608.8, "yearLow": 1114.85},
        "tradeInfo": {"totalTradedVolume": 5123456, "totalMarketCap": 196500000},
        "secInfo": {"sector": "Oil Gas & Consumable Fuels", "basicIndustry": "Refineries & Marketing",
                    "issuedSize": 13532472634},
        "lastUpdateTime": "17-Dec-2026 14:32:05",
    }]}
    q = parse_symbol_data(payload, NOW)
    assert q.ltp == 1452.0 and q.prev_close == 1445.3 and q.week52_high == 1608.8
    assert q.volume == 5123456 and q.sector.startswith("Oil")
    assert round(q.market_cap_cr) == round(13532472634 * 1452 / 1e7)   # from shares, not the unit-ambiguous field
    assert q.exchange_ts == datetime(2026, 12, 17, 9, 2, 5)            # 14:32:05 IST -> 09:02:05 UTC


def test_all_indices_and_names():
    rows = parse_all_indices({"timestamp": "17-Dec-2026 15:30", "data": [
        {"index": "NIFTY 50", "last": 24123.5, "variation": -50.2, "percentChange": -0.21, "previousClose": 24173.7},
        {"index": "NIFTY SMLCAP 100", "last": 17000, "variation": 10, "percentChange": 0.06}]}, NOW)
    assert rows[0].ltp == 24123.5 and rows[0].pchange == -0.21
    assert norm_index_name("NIFTY SMLCAP 100") == norm_index_name("NIFTY SMALLCAP 100")


def test_stocks_traded_prefers_eq_series():
    payload = {"total": {"data": [
        {"symbol": "ABC", "series": "BE", "lastPrice": "10.5", "pchange": 2, "totalTradedVolume": 100},
        {"symbol": "ABC", "series": "EQ", "lastPrice": "1,234.50", "pChange": 1.5, "previousClose": 1216.25,
         "totalTradedVolume": 5000, "totalTradedValue": 61.7}]}}
    (q,) = parse_stocks_traded(payload, NOW)
    assert q.ltp == 1234.5 and q.pchange == 1.5 and q.traded_value_cr == 0.62


def test_history_csv():
    csv_text = ('\ufeff"Symbol","Series","Date","Prev Close","Open Price","High Price","Low Price","Last Price",'
                '"Close Price","Average Price","Total Traded Quantity"\n'
                '"SBIN","EQ","16-Dec-2026","800.00","801.00","812.50","798.00","810.00","810.40","805.10","1,234,567"\n'
                '"SBIN","EQ","17-Dec-2026","810.40","811.00","815.00","805.00","806.00","806.25","809.10","2,000,000"\n')
    c = parse_history_csv(csv_text)
    assert [x.close for x in c] == [810.4, 806.25] and c[0].volume == 1234567


def test_bhavcopy_marks_eod():
    text = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
            "AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
            "TCS, EQ, 16-Dec-2026, 3200.00, 3210.00, 3250.00, 3190.00, 3240.00, 3245.10, 3230.00, 100000, 3230.00, 5000, 50000, 50.00\n")
    (q,) = parse_bhavcopy(text)
    assert q.data_status == "EOD" and q.ltp == 3245.1 and q.exchange_ts == datetime(2026, 12, 16, 10, 0)


def test_bse_shapes():
    q = parse_bse_header({"Header": {"PrevClose": "1523.05", "Open": "1525", "High": "1528.95", "Low": "1500.35",
                                     "LTP": "1505.45"}}, NOW)
    assert q.ltp == 1505.45 and q.change == round(1505.45 - 1523.05, 2)
    (s,) = parse_bse_sensex([{"indxnm": "SENSEX", "ltp": "79,123.45", "chg": "-120.10", "perchg": "-0.15",
                              "Prev_Close": "79243.55", "dttm": "17 Dec 2026 | 15:30"}], NOW)
    assert s.ltp == 79123.45 and s.pchange == -0.15


def test_angel_quote_row():
    q = AngelOneProvider.parse_quote_row({
        "exchange": "NSE", "tradingSymbol": "RELIANCE-EQ", "symbolToken": "2885", "ltp": 1452.0, "open": 1440.0,
        "high": 1462.0, "low": 1436.1, "close": 1445.3, "netChange": 6.7, "percentChange": 0.46,
        "tradeVolume": 5123456, "avgPrice": 1450.2, "52WeekHigh": 1608.8, "52WeekLow": 1114.85,
        "exchFeedTime": "17-Dec-2026 14:32:05"}, NOW)
    assert q.ltp == 1452.0 and q.prev_close == 1445.3 and q.week52_low == 1114.85 and q.data_status == "LIVE"


def test_bse_live_payload_shapes():
    """Shapes captured from api.bseindia.com on 17 Dec 2026 (after close)."""
    from backend.models import utcnow
    from backend.services.market_data.nse_public import parse_bse_header, parse_bse_sensex
    now = utcnow()
    hdr = {"CurrRate": {"LTP": "1243.80", "Chg": "+3.80", "PcChg": "+0.31"},
           "Header": {"PrevClose": "1240.00", "Open": "1241.00", "High": "1246.95", "Low": "1227.25",
                      "LTP": "1243.80", "Ason": "17 Dec 26 | 16:00"}}
    q = parse_bse_header(hdr, now)
    assert q.ltp == 1243.80 and q.prev_close == 1240.0 and q.pchange == 0.31
    assert q.exchange_ts is not None and q.exchange_ts.hour == 10 and q.exchange_ts.minute == 30  # 16:00 IST
    sx = parse_bse_sensex([{"indxnm": "SenSexValue", "ltp": "83,586.55", "chg": "+49.23", "perchg": "+0.06",
                            "dttm": "17 Dec 26 | 16:00", "Prev_Close": "83,537.32", "I_open": "83,407.57",
                            "High": "83,669.79", "Low": "82,946.72"}], now)
    assert sx[0].name == "SENSEX" and sx[0].ltp == 83586.55 and sx[0].exchange_ts is not None
