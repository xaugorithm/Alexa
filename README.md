# Paper desk
Paper trading only. It cannot place real orders. Not financial advice.

    python bot.py --demo                # offline, made-up prices
    python bot.py --demo --test-trade   # force one paper buy
    python bot.py                       # real Coinbase prices

Open `data_demo/dashboard.html` (demo) or `data/dashboard.html` (real).

On GitHub: Settings > Actions > General > allow read and write, then Actions > paper-desk > Run workflow.
To see the dashboard, download `data/dashboard.html` and open it.

- Create `data/KILL` to stop new buys. Exits and stop-losses still run.
- Stops are checked only when the bot runs (every 6 hours), so paper fills are optimistic. Price action in the entry candle is only checked against the latest price.
- Verdicts are permanent. Delete `data/` to start over.
- Not included: Grok, AI chat, news/X scanning, live trading, weekly lessons.

Run the checks: `python test_bot.py`
