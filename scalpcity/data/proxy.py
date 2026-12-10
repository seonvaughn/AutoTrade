"""Stand-in history for the futures city: each micro future replayed from its ETF's real minute bars, scaled.

There is no futures history in the cloud session (Alpaca and the free Polygon plan have none), so backtests use
SPY for MES, QQQ for MNQ and GLD for MGC, multiplied by the price ratio in core/futures.py SPECS and rounded to the
future's tick. This is an approximation: the real future trades nearly 24 hours, carries a basis to its ETF that
drifts, and has its own volume. Results say how the rules behave on that price path, not what the future earned.
Live paper trading uses the real contract prices from Interactive Brokers.
"""
from __future__ import annotations

from datetime import date

from ..core.events import Candle
from ..core.futures import round_tick, spec
from .bars import BarLoader


def _scale(c: Candle, root: str, ratio: float, tick: float) -> Candle:
    return Candle(root, c.start, round_tick(c.open * ratio, tick), round_tick(c.high * ratio, tick),
                  round_tick(c.low * ratio, tick), round_tick(c.close * ratio, tick), c.volume)


class ProxyBarLoader:
    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.inner = BarLoader("alpaca", cfg.data.csv_dir)

    def load(self, root: str, day: date) -> list[Candle]:
        s = spec(self.cfg, root)
        return [_scale(b, root, s["ratio"], s["tick"]) for b in self.inner.load(s["proxy"], day)]


async def proxy_daily(cfg, start: date, end: date) -> dict[str, list[Candle]]:
    from .daily import load_daily
    out = {}
    for root in cfg.symbols:
        s = spec(cfg, root)
        got = await load_daily([s["proxy"]], start, end, "alpaca", cfg.data.daily_dir)
        out[root] = [_scale(b, root, s["ratio"], s["tick"]) for b in got.get(s["proxy"], [])]
    return out


async def proxy_premarket(cfg, start: date, end: date) -> dict[str, dict[str, list[float]]]:
    from .premarket import load_premarket
    out = {}
    for root in cfg.symbols:
        s = spec(cfg, root)
        got = await load_premarket([s["proxy"]], start, end, "alpaca", cfg.data.daily_dir)
        out[root] = {d: [round_tick(hi * s["ratio"], s["tick"]), round_tick(lo * s["ratio"], s["tick"])]
                     for d, (hi, lo) in got.get(s["proxy"], {}).items()}
    return out


async def futures_daily(cfg, start: date, end: date, live: bool) -> dict[str, list[Candle]]:
    """Daily candles for the futures city: the real contracts from Interactive Brokers when live, else the ETF
    stand-ins."""
    if live and cfg.data.live_data != "proxy":
        from .ibkr_data import ib_daily
        return await ib_daily(cfg, start, end)
    if live:
        return await proxy_daily(cfg, start, end)
    if cfg.data.source == "proxy":
        return await proxy_daily(cfg, start, end)
    return {}


async def futures_premarket(cfg, start: date, end: date, live: bool) -> dict[str, dict[str, list[float]]]:
    """Pre-market (04:00-09:30 ET) high and low per day: from the real contracts live, else the ETF stand-ins."""
    if live and cfg.data.live_data != "proxy":
        from .ibkr_data import ib_premarket
        return await ib_premarket(cfg, start, end)
    if live:
        return await proxy_premarket(cfg, start, end)
    if cfg.data.source == "proxy":
        return await proxy_premarket(cfg, start, end)
    return {}


class ProxyLiveClient:
    """Live futures city without Interactive Brokers: today's and past minute bars of each root's ETF, scaled."""

    def __init__(self, cfg) -> None:
        from .alpaca_data import AlpacaDataClient
        self.cfg = cfg
        self.client = AlpacaDataClient(cfg.data.alpaca_stock_feed)

    async def minute_bars(self, root: str, day: date) -> list[Candle]:
        s = spec(self.cfg, root)
        return [_scale(b, root, s["ratio"], s["tick"]) for b in await self.client.minute_bars(s["proxy"], day)]

    async def quote(self, contract):
        return None                     # the futures city's paper ledger prices from the live ticks (SimChain)

    async def close(self) -> None:
        await self.client.close()


class ProxyStream:
    """Live ETF prices scaled to each future, shifted onto the real futures price whenever one arrives (a TradingView
    alert carries it: PriceAnchor), so stops and targets set on futures prices line up with the stand-in feed.
    Polls Alpaca's latest trades every `data.quote_poll_seconds` instead of opening a stream: the free plan allows one
    stream per account, and the options city on the same Mac uses it."""

    def __init__(self, cfg, on_trade, on_status=None) -> None:
        from .alpaca_data import AlpacaDataClient
        self.cfg, self.on_trade, self.on_status = cfg, on_trade, on_status
        self.root_of: dict[str, str] = {spec(cfg, r)["proxy"]: r for r in cfg.symbols}
        self.basis: dict[str, float] = {r: 0.0 for r in cfg.symbols}
        self.last_etf: dict[str, float] = {}
        self.seen: dict[str, str] = {}
        self.client = AlpacaDataClient(cfg.data.alpaca_stock_feed)

    def price(self, root: str, etf_price: float) -> float:
        s = spec(self.cfg, root)
        return round_tick(etf_price * s["ratio"] + self.basis.get(root, 0.0), s["tick"])

    def anchor(self, root: str, price: float) -> None:
        etf = self.last_etf.get(root)
        if etf:
            self.basis[root] = price - etf * spec(self.cfg, root)["ratio"]

    async def _on_etf(self, sym, ts, price, size) -> None:
        root = self.root_of.get(sym)
        if root:
            self.last_etf[root] = price
            await self.on_trade(root, ts, self.price(root, price), size)

    async def poll_once(self) -> None:
        from .alpaca_data import parse_ts
        body = (await self.client._get("/v2/stocks/trades/latest",
                                       {"symbols": ",".join(sorted(self.root_of)),
                                        "feed": self.cfg.data.alpaca_stock_feed})).json()
        for sym, t in (body.get("trades") or {}).items():
            stamp = f"{t.get('t')}{t.get('p')}"
            if self.seen.get(sym) == stamp:
                continue                                  # nothing new since the last poll
            self.seen[sym] = stamp
            await self._on_etf(sym, parse_ts(t["t"]), float(t["p"]), float(t.get("s") or 0))

    async def run(self) -> None:
        import asyncio
        if self.on_status:
            await self.on_status("info", f"stand-in prices: polling {', '.join(sorted(self.root_of))} for "
                                         f"{', '.join(self.cfg.symbols)}")
        failing = False
        while True:
            try:
                await self.poll_once()
                if failing and self.on_status:
                    await self.on_status("info", "stand-in prices back")
                failing = False
            except Exception as exc:  # noqa: BLE001 - keep polling; the stale-data pause covers the gap
                if not failing and self.on_status:
                    await self.on_status("warning", f"stand-in prices unavailable: {exc}")
                failing = True
            await asyncio.sleep(max(1.0, self.cfg.data.quote_poll_seconds))
