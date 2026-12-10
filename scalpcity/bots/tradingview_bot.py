"""TradingView alerts as setups (owner, 2026-12-10: "connect TradingView").

A small web receiver of its own (not the city's server, so the city and its kill switch are never exposed): TradingView
POSTs an alert to http://127.0.0.1:<tradingview.port>/alert through a tunnel (docs/tradingview.md). The alert's JSON
must carry the secret phrase from the environment variable SCALPCITY_TV_SECRET; anything else is refused.

    {"secret": "...", "ticker": "{{ticker}}", "action": "buy", "price": {{close}}, "stop": 512.4, "target": 520.0}

- action: buy / long / call -> a CALL setup (options city: buy a call; futures city: go long); sell / short / put -> PUT.
- stop and target are optional: without them the stop is `tradingview.default_stop_atr` 1-minute ATRs away and the
  target `smc.target_r` times that risk.
- The alert becomes an ordinary Signal (trigger `tradingview`): the signal filter, research gate (news, morning plan,
  lessons, reward:risk), sizing, risk manager, daily limits and the 15:55 flatten all apply. No alert opens a position
  on its own, and the edge tracker scores every alert's outcome so they can be judged like any other setup.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..core import calendar as cal
from ..core.events import Alert, CandleClosed, ExitRequest, PriceAnchor, Side, Signal, Tick
from .signal_bots import _ChartSignalBot

BUY = {"buy", "long", "call", "bull", "bullish"}
SELL = {"sell", "short", "put", "bear", "bearish"}
EXIT = {"exit", "close", "flat", "flatten"}


def merged(body: dict) -> dict:
    """A Pine strategy's alert is often {"secret": ..., "data": {{strategy.order.alert_message}}}: flatten it."""
    out = {k: v for k, v in body.items() if k != "data"}
    if isinstance(body.get("data"), dict):
        out.update({k: v for k, v in body["data"].items() if k != "secret"})
    return out


def root_of(ticker: str) -> str:
    """TradingView ticker -> our symbol: NASDAQ:QQQ -> QQQ, CME_MINI:MES1! -> MES, MESZ2026 -> MES."""
    t = str(ticker or "").upper().split(":")[-1].strip()
    t = re.sub(r"\d!$", "", t)
    m = re.match(r"^(MES|MNQ|MGC|ES|NQ|GC)[FGHJKMNQUVXZ]\d{1,4}$", t)
    return m.group(1) if m else t


class TradingViewBot(_ChartSignalBot):
    name = "tradingview"
    skill = "Receive TradingView alerts (secret-checked webhook) and hand them to the research gate as setups"
    trigger = "tradingview"

    def setup(self) -> None:
        super().setup()
        self.price: dict[str, float] = {}
        self.recent: list[float] = []
        self.received = 0
        self.on(CandleClosed, self.on_closed_candle)

    def on_tick(self, t: Tick) -> None:
        self.price[t.symbol] = t.price

    def on_closed_candle(self, e: CandleClosed) -> None:
        self.price[e.candle.symbol] = e.candle.close   # the last close, until live ticks arrive

    def secret(self) -> str:
        return os.environ.get(self.cfg.tradingview.secret_env, "")

    def exit_of(self, body: dict) -> tuple[ExitRequest | None, str]:
        """An exit alert (action exit/close/flat) -> an ExitRequest for that symbol."""
        body = merged(body)
        secret = self.secret()
        if not secret or not hmac.compare_digest(str(body.get("secret", "")), secret):
            return None, "wrong or missing secret"
        sym = root_of(body.get("ticker") or body.get("symbol"))
        if sym not in self.cfg.symbols:
            return None, f"{sym or '?'} is not one of this city's tickers ({', '.join(self.cfg.symbols)})"
        why = str(body.get("reason") or body.get("note") or "TradingView exit")[:60]
        return ExitRequest(cal.now_et(), sym, f"tradingview: {why}"), ""

    def parse(self, body: dict) -> tuple[Signal | None, str]:
        """An alert -> a Signal, or None and why not."""
        body = merged(body)
        tv = self.cfg.tradingview
        secret = self.secret()
        if not secret or not hmac.compare_digest(str(body.get("secret", "")), secret):
            return None, "wrong or missing secret"
        sym = root_of(body.get("ticker") or body.get("symbol"))
        if sym not in self.cfg.symbols:
            return None, f"{sym or '?'} is not one of this city's tickers ({', '.join(self.cfg.symbols)})"
        action = str(body.get("action") or body.get("side") or "").lower()
        side = Side.CALL if action in BUY else Side.PUT if action in SELL else None
        if side is None:
            return None, "action must be buy/long/call or sell/short/put"
        way = 1 if side is Side.CALL else -1
        try:
            price = float(body.get("price") or self.price.get(sym) or 0)
            stop = float(body["stop"]) if body.get("stop") not in (None, "") else None
            target = float(body["target"]) if body.get("target") not in (None, "") else None
        except (TypeError, ValueError):
            return None, "price, stop and target must be numbers"
        if price <= 0:
            return None, f"no price for {sym} yet"
        atr = self.atr.get(sym)
        if stop is None:
            if not atr:
                return None, f"no stop given and {sym}'s ATR isn't ready yet"
            stop = price - way * tv.default_stop_atr * atr
        if way * (price - stop) <= 0:
            return None, "the stop is on the wrong side of the price"
        if target is None:
            target = price + way * self.cfg.smc.target_r * abs(price - stop)
        if way * (target - price) <= 0:
            return None, "the target is on the wrong side of the price"
        note = str(body.get("note") or body.get("strategy") or "")[:120]
        sig = Signal(cal.now_et(), sym, self.trigger, side, price, price, atr, ema50=self.ema.get(sym),
                     vwap=self.vwap.get(sym), stop=stop, target=target,
                     setup={"source": "tradingview", "note": note, "ticker": str(body.get("ticker", ""))[:40]})
        return sig, ""

    def app(self):
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        @app.post("/alert")
        async def alert(request: Request):
            now = time.monotonic()
            self.recent = [t for t in self.recent if now - t < 60] + [now]
            if len(self.recent) > self.cfg.tradingview.max_alerts_per_minute:
                return JSONResponse({"ok": False, "error": "too many alerts"}, status_code=429)
            raw = await request.body()
            if len(raw) > 4096:
                return JSONResponse({"ok": False, "error": "alert too large"}, status_code=413)
            try:
                body = json.loads(raw)
                assert isinstance(body, dict)
            except Exception:  # noqa: BLE001
                return JSONResponse({"ok": False, "error": "send the alert message as JSON"}, status_code=400)
            action = str(merged(body).get("action") or merged(body).get("side") or "").lower()
            if action in EXIT:
                req, why = self.exit_of(body)
                if req is None:
                    code = 403 if why.startswith("wrong") else 400
                    await self.bus.emit(Alert(cal.now_et(), "warning", f"TradingView alert refused: {why}"))
                    return JSONResponse({"ok": False, "error": why}, status_code=code)
                price = merged(body).get("price")
                if price not in (None, ""):
                    await self.bus.emit(PriceAnchor(req.ts, req.symbol, float(price)))
                await self.bus.emit(Alert(req.ts, "info", f"TradingView exit alert: close {req.symbol}"))
                await self.bus.emit(req)
                return {"ok": True, "symbol": req.symbol, "action": "exit"}
            sig, why = self.parse(body)
            if sig is None:
                code = 403 if why.startswith("wrong") else 400
                await self.bus.emit(Alert(cal.now_et(), "warning", f"TradingView alert refused: {why}"))
                return JSONResponse({"ok": False, "error": why}, status_code=code)
            self.received += 1
            await self.bus.emit(PriceAnchor(sig.ts, sig.symbol, sig.close))
            await self.bus.emit(Alert(cal.now_et(), "info", f"TradingView alert: {sig.side.value} {sig.symbol} "
                                                             f"@ {sig.close:,.2f} (stop {sig.stop:,.2f}, "
                                                             f"target {sig.target:,.2f})"))
            await self.bus.emit(sig)
            return {"ok": True, "symbol": sig.symbol, "side": sig.side.value}

        return app

    async def start(self) -> None:
        if not self.ctx.live:
            return
        if not self.secret():
            self.log.warning("tradingview is enabled but %s isn't set: alerts are refused until it is",
                             self.cfg.tradingview.secret_env)
            return
        import uvicorn
        tv = self.cfg.tradingview
        server = uvicorn.Server(uvicorn.Config(self.app(), host="127.0.0.1", port=tv.port, log_level="warning",
                                               lifespan="off"))
        server.install_signal_handlers = lambda: None
        self.server = server
        self.spawn(self._serve(server))
        self.log.info("TradingView alerts: listening on http://127.0.0.1:%d/alert", tv.port)

    async def _serve(self, server) -> None:
        try:
            await server.serve()
        except (SystemExit, Exception) as exc:  # noqa: BLE001 - alerts must never take trading down
            self.log.error("TradingView receiver stopped: %r; trading continues without it", exc)

    async def stop(self) -> None:
        if getattr(self, "server", None):
            self.server.should_exit = True
        await super().stop()
