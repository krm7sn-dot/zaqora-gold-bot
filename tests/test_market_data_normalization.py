import datetime as dt
import pytest
from unified_bot.market_data import CandleNormalizationError, normalize_candles
from gold_bot.gold_ultra_engine import GoldUltraEngine
from qawi_bot.forex_ultra_engine import ForexUltraEngine
UTC=dt.timezone.utc

def bars(count=8,interval=300,now=None):
    now=now or dt.datetime(2026,12,21,12,0,tzinfo=UTC).timestamp()
    start=now-(count+2)*interval
    rows=[]
    for i in range(count):
        stamp=dt.datetime.fromtimestamp(start+i*interval,UTC)
        rows.append({"datetime":stamp.isoformat().replace("+00:00","Z"),"open":"2650.123456789","high":"2652.123456789","low":"2649.123456789","close":"2651.123456789","volume":"12.75","volume_source":"exchange_real"})
    return rows,now

@pytest.mark.parametrize("reverse",[False,True])
def test_both_orders_are_normalized_ascending(reverse):
    rows,now=bars()
    result=normalize_candles(list(reversed(rows)) if reverse else rows,"5min",now=now)
    stamps=[r["datetime"] for r in result]
    assert stamps==sorted(stamps) and len(result)==len(rows)

def test_decimal_strings_and_real_volume_preserved():
    rows,now=bars()
    result=normalize_candles(rows,"5min",now=now)
    assert result[-1]["close"]==float("2651.123456789")
    assert result[-1]["volume"]==12.75 and result[-1]["volume_source"]=="exchange_real"

@pytest.mark.parametrize("alias",["date","timestamp"])
def test_time_aliases_become_utc(alias):
    rows,now=bars()
    for i,row in enumerate(rows):
        value=row.pop("datetime")
        row[alias]=value if alias=="date" else int(dt.datetime.fromisoformat(value.replace("Z","+00:00")).timestamp())
    result=normalize_candles(rows,"5min",now=now)
    assert result[0]["datetime"].endswith("Z")

def test_millisecond_epoch_supported():
    rows,now=bars()
    for row in rows:
        stamp=dt.datetime.fromisoformat(row.pop("datetime").replace("Z","+00:00")).timestamp()
        row["timestamp"]=int(stamp*1000)
    assert len(normalize_candles(rows,"5min",now=now))==len(rows)

def test_forming_bar_excluded():
    rows,now=bars()
    rows.append({"datetime":dt.datetime.fromtimestamp(now-60,UTC).isoformat(),"open":"1","high":"2","low":"1","close":"2","volume":"1","volume_source":"exchange_real"})
    result=normalize_candles(rows,"5min",now=now)
    assert all(dt.datetime.fromisoformat(r["datetime"].replace("Z","+00:00")).timestamp()+300<=now for r in result)

def test_internal_gap_rejected():
    rows,now=bars()
    t=dt.datetime.fromtimestamp(now-7000,dt.timezone.utc)
    rows[4]["datetime"]=t.isoformat()
    with pytest.raises(CandleNormalizationError,match="gap"): normalize_candles(rows,"5min",now=now)

@pytest.mark.parametrize("bad",[None,"NaN","inf","bad"])
def test_invalid_ohlc_rejected(bad):
    rows,now=bars(); rows[2]["close"]=bad
    with pytest.raises(CandleNormalizationError): normalize_candles(rows,"5min",now=now)

def test_missing_zero_and_synthetic_volume_not_counted():
    rows,now=bars()
    rows[0]["volume"]="0"; rows[1].pop("volume"); rows[2]["volume_source"]="synthetic"
    result=normalize_candles(rows,"5min",now=now)
    assert result[0]["volume_source"]=="missing" and result[0]["volume"]==0
    assert result[1]["volume_source"]=="missing" and result[2]["volume"]==0

def test_engine_volume_profile_rejects_synthetic_for_both():
    rows,now=bars(70)
    clean=normalize_candles(rows,"5min",now=now)
    synthetic=[dict(r,volume_source="synthetic") for r in clean]
    for engine in (GoldUltraEngine(synthetic,clean),ForexUltraEngine(synthetic,clean)):
        profile=engine.analyze_volume_profile_full()
        assert profile["poc"] is None and profile["buy_pct"]==50.0

def test_engines_wait_on_malformed_data():
    rows,now=bars(70); clean=normalize_candles(rows,"5min",now=now)
    broken=[dict(r) for r in clean]; broken[2]["close"]=float("nan")
    assert GoldUltraEngine(broken,clean).evaluate_gold()["signal"]=="WAIT"
    assert ForexUltraEngine(broken,clean).evaluate_forex()["signal"]=="WAIT"

@pytest.mark.parametrize("timeframe,seconds", [("5min",300),("15min",900),("1h",3600),("4h",14400),("1day",86400)])
@pytest.mark.parametrize("risk_module", ["gold","forex"])
def test_freshness_rejects_stale_closed_bar_for_all_supported_frames(timeframe,seconds,risk_module):
    from gold_bot.risk_engine import check_candle_freshness as gold_freshness
    from qawi_bot.risk_engine import check_candle_freshness as forex_freshness
    now=dt.datetime(2026,12,21,12,0,tzinfo=UTC).timestamp()
    old=now-(seconds*5)
    candles=[{"datetime":dt.datetime.fromtimestamp(old+i*seconds,UTC).isoformat(),"open":"1","high":"2","low":"1","close":"2"} for i in range(3)]
    checker=gold_freshness if risk_module=="gold" else forex_freshness
    ok,reason=checker(candles,timeframe,now=now)
    assert not ok and "Stale" in reason

@pytest.mark.parametrize("risk_module", ["gold","forex"])
def test_freshness_accepts_timestamp_alias_for_last_normalized_bar(risk_module):
    from gold_bot.risk_engine import check_candle_freshness as gold_freshness
    from qawi_bot.risk_engine import check_candle_freshness as forex_freshness
    now=dt.datetime(2026,12,21,12,0,tzinfo=UTC).timestamp()
    candles=[
        {"timestamp":now-600,"open":1,"high":2,"low":1,"close":2},
        {"timestamp":now-300,"open":1,"high":2,"low":1,"close":2},
    ]
    checker=gold_freshness if risk_module=="gold" else forex_freshness
    assert checker(candles,"5min",now=now)[0]

def test_exchange_real_volume_remains_eligible_in_both_engines():
    rows,now=bars(70)
    normalized=normalize_candles(rows,"5min",now=now)
    gold=GoldUltraEngine(normalized,normalized).analyze_volume_profile_full()
    forex=ForexUltraEngine(normalized,normalized).analyze_volume_profile_full()
    assert gold["poc"] is not None
    assert forex["poc"] is not None
