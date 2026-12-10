"""TradingView alerts (bots/tradingview_bot.py): secret-checked, turned into ordinary setups, never a bypass."""
import asyncio
from datetime import date

from scalpcity.bots.tradingview_bot import root_of
from scalpcity.core import calendar as cal
from scalpcity.core.config import ExitRules, Sizing, WorkerConfig
from scalpcity.core.events import Heartbeat, OrderIntent, Side, Signal, Tick
from scalpcity.orchestrator import Orchestrator, bot_order
from tests.conftest import make_cfg

D = date(2026, 12, 10)


def system(monkeypatch, secret="s3cret phrase"):
    monkeypatch.setenv("SCALPCITY_TV_SECRET", secret)
    cfg = make_cfg(workers=[WorkerConfig(name="QQQ OG", symbol="QQQ", triggers=["tradingview"],
                                         sizing=Sizing(mode="risk", risk=300, max_contracts=20),
                                         exits=ExitRules(measure="structure", max_hold_minutes=390),
                                         daily_goal=10_000, max_daily_loss=10_000)])
    cfg.tradingview.enabled = True
    return Orchestrator(cfg, db_path=":memory:", dashboard=False)


def test_tradingview_tickers_map_to_the_city_symbols():
    assert root_of("NASDAQ:QQQ") == "QQQ" and root_of("AMEX:SPY") == "SPY"
    assert root_of("CME_MINI:MES1!") == "MES" and root_of("MESZ2026") == "MES" and root_of("COMEX:MGC1!") == "MGC"


def test_the_receiver_is_only_built_when_enabled():
    cfg = make_cfg()
    assert "tradingview" not in [c.name for c in bot_order(cfg)]
    cfg.tradingview.enabled = True
    assert "tradingview" in [c.name for c in bot_order(cfg)]


def test_alerts_need_the_secret_and_a_valid_setup(monkeypatch):
    o = system(monkeypatch)
    tv = o.ctx.bots["tradingview"]
    tv.price["QQQ"], tv.atr["QQQ"] = 700.0, 0.5
    assert tv.parse({"secret": "nope", "ticker": "QQQ", "action": "buy"})[1] == "wrong or missing secret"
    assert "not one of this city's tickers" in tv.parse({"secret": "s3cret phrase", "ticker": "BTCUSD",
                                                         "action": "buy"})[1]
    assert "wrong side" in tv.parse({"secret": "s3cret phrase", "ticker": "QQQ", "action": "buy", "stop": 701})[1]
    sig, _ = tv.parse({"secret": "s3cret phrase", "ticker": "NASDAQ:QQQ", "action": "buy"})
    assert sig.side is Side.CALL and sig.stop == 699.5 and sig.target == 700.5      # 1 ATR stop, 1R target
    sig, _ = tv.parse({"secret": "s3cret phrase", "ticker": "QQQ", "action": "sell", "price": 700, "stop": 702,
                       "target": 696})
    assert sig.side is Side.PUT and (sig.stop, sig.target) == (702, 696) and sig.trigger == "tradingview"


def test_an_alert_goes_through_the_normal_pipeline_to_an_order(monkeypatch):
    o = system(monkeypatch)
    intents = []
    o.bus.subscribe(OrderIntent, intents.append, "t")
    t0 = cal.at(D, "10:00")

    async def go():
        await o.bus.emit(Heartbeat(cal.at(D, "09:29")))
        await o.bus.emit(Heartbeat(t0))
        await o.bus.emit(Tick(t0, "QQQ", 700.0, 1))
        sig = Signal(t0, "QQQ", "tradingview", Side.CALL, 700.0, 700.0, 0.5, stop=699.0, target=702.0)
        await o.bus.emit(sig)
    asyncio.run(go())
    assert intents and intents[0].contract.underlying == "QQQ" and intents[0].signal.trigger == "tradingview"


def test_webhook_refuses_a_wrong_secret(monkeypatch):
    from fastapi.testclient import TestClient
    o = system(monkeypatch)
    client = TestClient(o.ctx.bots["tradingview"].app())
    r = client.post("/alert", json={"secret": "guess", "ticker": "QQQ", "action": "buy"})
    assert r.status_code == 403 and r.json()["ok"] is False
    assert client.post("/alert", content=b"not json").status_code == 400
