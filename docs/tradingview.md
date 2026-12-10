# TradingView → the futures city

Since 2026-12-10 the futures city (MES, MNQ, MGC) takes **every trade from TradingView**:

**TradingView strategy fires an alert → webhook → the futures city's alert receiver → the bots' checks → paper trade**

- **TradingView decides:** the Pine strategy in `tradingview/scalpcity_orb_ntz.pine` (the 15-minute opening-range
  retest outside the no-trading zone, docs/videos/boring-orb-ntz.md) sends each entry with its stop and target, and
  each exit.
- **The bots can still veto** (the owner's choice): news days, the morning study, lessons learned, at least 1:1
  reward to risk, the trading windows (09:35–11:00, then 13:00–15:30 if no morning trade).
- **Safety rails stay on:** $300 risk per trade (contracts from the stop distance), 2 trades a day, $900 daily loss
  limit and kill switch, 15:55 flatten, stale-data pause.
- **Where trades fill:**
  - Now: the city's own paper ledger (`broker.name: sim`). It's priced from live SPY / QQQ / GLD trades on your Alpaca
    feed, scaled to MES / MNQ / MGC and shifted onto the real futures price each alert carries.
  - Later: Interactive Brokers paper (`broker.name: ibkr`, `data.live_data: ibkr`) once that account unlocks.
- **TradingView can't take orders from programs,** so its own paper account isn't used. Its charts are on floor 7 of
  every tower.
- **Every alert is scored,** win or loss, so after a few weeks we can judge the TradingView strategy on its record.

## Safety of the receiver
- It's a separate tiny web server on your Mac (port 8771), with one address: `/alert`. The city screen, its kill switch
  and your Alpaca keys are never reachable from the internet.
- It accepts only alerts whose JSON carries your secret phrase (`SCALPCITY_TV_SECRET` in `.env`), up to 30 a minute.
- An alert can only *propose* a trade or *close* one; it can't change settings, sizes or limits.

## One-time setup (Mac)
1. **TradingView plan with webhooks.** Webhook alerts need a paid TradingView plan (Essential or higher).
2. **A secret phrase.** Add a line to `~/AutoTrade/.env`:
   `SCALPCITY_TV_SECRET=<a long random phrase>`. Never share it; it's what stops strangers sending alerts.
3. **A tunnel so TradingView can reach your Mac.** ngrok's free plan includes one permanent address:
   - `brew install ngrok` (or download it from ngrok.com);
   - sign up at ngrok.com and run the `ngrok config add-authtoken …` line it shows you;
   - in the ngrok dashboard, claim your free static domain (e.g. `something.ngrok-free.app`);
   - add a line to `.env`: `NGROK_DOMAIN=something.ngrok-free.app`.
   The futures launcher then starts the tunnel by itself and prints the webhook URL:
   `https://something.ngrok-free.app/alert`.
4. **The strategy on TradingView.**
   - Open the Pine Editor, paste `tradingview/scalpcity_orb_ntz.pine`, save, and add it to a **5-minute** chart of
     `MES1!` (repeat for `MNQ1!` and `MGC1!`).
   - Create an alert:
     - Condition: the strategy, "Order fills and alert() function calls".
     - Webhook URL: the one above.
     - Message, exactly: `{"secret":"YOUR_PHRASE","data":{{strategy.order.alert_message}}}`.
   - One alert per chart.
5. **Start the city:** double-click `Start Futures City.command`. It needs your Alpaca keys in `.env` for the
   stand-in prices.

## Alert format (for your own scripts)
```json
{"secret": "YOUR_PHRASE", "ticker": "MES1!", "action": "buy", "price": 6850.25, "stop": 6843.0, "target": 6861.0}
{"secret": "YOUR_PHRASE", "ticker": "MES1!", "action": "exit"}
```
- `action`: `buy`/`long` or `sell`/`short` to propose an entry; `exit`/`close`/`flat` to close the position.
- `stop` and `target` are optional: without them, the stop is 1 one-minute ATR away and the target 1R.
- The ticker may be `MES1!`, `CME_MINI:MES1!` or `MESZ2026`.

## Honest limits
- The Pine strategy hasn't been run on TradingView from here (no TradingView access in the cloud). If the Pine
  Editor shows an error, paste it to Claude.
- The stand-in prices drift from the real futures between alerts (ETF vs futures, overnight gap). Each alert
  re-anchors them; Interactive Brokers data removes the drift.
- In our June–October tests this opening-range rule was positive in discovery but slightly negative on unseen months
  (docs/research-log.md). It is not proven. TradingView's own strategy tester will show its own approximation.
