# kalshi-trade-gate

A pre-trade safety check that every automated prediction-market order has to pass before it is placed.

It was built because an AI agent (Grok Bot) places the trades. Prompts and promises are not a risk
control, so the limits live in code: the agent can propose an order, but it cannot talk its way past the gate, edit a
threshold in conversation, or approve its own exceptions. If any hard rule fails, the order is not placed.

Built with Grok Bot. Used in a live small-account test since Nov 2026.

> Not affiliated with Kalshi. Not financial advice. This is a safety layer, not a trading strategy, and it does not
> make a bad strategy profitable. Read the code and test it with mock data before pointing it at real money.

## What it checks

Every threshold is in [`rules.json`](rules.json), not in code. **Hard** rules cannot be overridden by anyone, including a
human approval id. **Soft** rules can be overridden only by a human-recorded approval for that exact order.

| # | Rule | Default | Kind |
|---|------|---------|------|
| 1 | Limit orders only; price is an integer 1-99 cents | on | hard |
| 2 | Max stake per automated trade | 5% of cash | soft |
| 3 | Auto-trade needs a stated win chance and score | win chance ≥ 80%, score ≥ 8 | soft |
| 4 | Expected return after fees must clear a floor | ≥ 10% (≥ 5% when win chance ≥ 95%) | soft |
| 5 | Market must settle soon | within 36 hours | soft |
| 6 | Evidence is required (official data or a cited source, never model opinion alone) | on | hard |
| 7 | Drawdown pause: refuse new buys when account value is 15% below its deposit-adjusted peak; sticky until a human resets it | 15% | hard |
| 8 | Learning budget: small capped bets for calibrating the estimator | $5 per bet, $40 per week, pause if the account is under $200 | soft |
| 9 | Weather markets are paper-only (live orders rejected; `--paper` simulates) | on | hard |
| 10 | Same-day quake block: no resting or post-only bids on earthquake markets on the day they close | on | hard |
| 11 | Fee math: quadratic fees, rounded up to $0.0001, conservative fallback when fee data is missing (never $0) | on | n/a |
| 12 | Resting bids need an expiry (≤ 12 h, before close); max 4 resting orders | on | soft |
| 13 | Correlated positions share one cap (for example the same city-day) | 5% of cash | soft |
| 14 | No second buy in a market already held; buying the opposite side counts as a sell and needs approval | on | soft |
| 15 | Optional blocked categories / title keywords (ships blocking politics) | on | hard |
| 16 | Fail closed: missing market data, missing category, missing close time, or an incomplete portfolio snapshot means reject | on | hard |

Why the quake rule exists: a resting bid on a same-day earthquake market can fill seconds after a large quake, when the
price on the book is already stale. Only a limit that fills immediately, right after a fresh official-feed check, is
allowed.

Rejections explain themselves, exit with code `2`, and are logged. Data errors exit `3`. Approvals exit `0`.

## Safe by default

* `execution_enabled` is `false` in `rules.json`. Out of the box the gate only validates (`--check-only` behaviour).
* The gate never reads credentials. Reads go through a command you supply (`get_command`), and placement goes through
  another you supply (`order_command`). Authentication lives in those, not here.
* When the gate approves a live order it writes a one-time pass (a hash plus a 60-second expiry) and hands the matching
  nonce to your order command in `TRADE_GATE_PASS`. Make your order command refuse to run without a valid pass, so the
  gate is the only path to the exchange.
* Overrides are ids recorded by a human in `<state>/approvals.json`, tied to one exact ticker, side, count and price,
  with an expiry. A claim like "the owner said it's fine" is not an approval. Keep that file out of the agent's write access.
* Resetting a drawdown pause needs `--reset-drawdown-pause --human-reviewed`.

## How it fits into a multi-agent setup

The gate is one layer in a small team of AI agents that run on schedules. It is the last layer before the exchange.
The other layers are habits around it, and they don't replace it.

* **Auditor step.** When one agent reports a result or says the owner approved something, another agent checks that
  claim against the original record before anything acts on it. A missing record counts as no approval.
* **Run discipline.** Each scheduled run reads and updates a progress file and drops leftovers older than 24 hours. A failing step
  gets at most three retries and is then marked blocked. A failure seen twice becomes a new hard check or rule.
* **Paper first, then tiny live bets.** A new strategy or market type runs on paper, or under the capped learning
  budget (rule 8), before it can trade at normal size. Weather markets stay paper-only (rule 9) until the paper record
  justifies more.
* **Humans own the limits.** Agents can suggest a new rule or a changed threshold, but it goes into `rules.json`
  only after a person approves it, and no agent can approve its own change. The same-day quake block (rule 10) went in this way.

## Quick start (no network, no credentials)

Requires Python 3.9+ and nothing else.

```bash
python3 -m unittest discover -s tests -t .
```

Dry-run against the synthetic snapshot in `examples/snapshot.json` (a fictional $1,000 account):

```text
$ python3 order_gate.py --ticker KXDEMOGAME-10DEC26-HOME --side yes --count 20 --price 82 \
    --win-chance 0.95 --score 8.5 --evidence "official data" --check-only
GATE APPROVE_CHECK_ONLY: normal buy YES 20 x KXDEMOGAME-10DEC26-HOME @ 82c (max $16.61; cash $1000.00, account $1000.00)
  note: drawdown 0.00% below peak (ok, limit 15%)
  note: settles Wed Dec 09 07:00 PM (9.0 h away)
  note: max cost $16.6067 incl. est. taker fee $0.2067 (KXDEMOGAME, quadratic M=1, source series); ROI if it wins 20.4%
  note: expected ROI at 95% win chance: 14.4%

$ python3 order_gate.py --ticker KXDEMOGAME-10DEC26-HOME --side yes --count 70 --price 82 \
    --win-chance 0.75 --score 7 --evidence "hunch" --check-only
GATE REJECT: normal buy YES 70 x KXDEMOGAME-10DEC26-HOME @ 82c (max $58.12; cash $1000.00, account $1000.00)
  REJECT: win chance 75% < 80% required for normal
  REJECT: score 7.0 < 8.0
  REJECT: expected ROI -9.7% < 10% required
  REJECT: cost $58.12 > 5% of cash ($50.00)
  REJECT: correlated group event:KXDEMOGAME-10DEC26: $0.00 open/resting + $58.12 > cap $50.00
  ...

$ python3 order_gate.py --ticker KXBIGGESTQUAKE-09DEC26-6.0 --side no --count 5 --price 78 --expire 1796839200 \
    --type learning --win-chance 0.8 --score 6 --evidence "feed check" --check-only
GATE REJECT: learning buy NO 5 x KXBIGGESTQUAKE-09DEC26-6.0 @ 78c (max $3.90; cash $1000.00, account $1000.00)
  REJECT: same-day quake market (KXBIGGESTQUAKE-09DEC26-6.0): no resting orders; closes Dec 09 06:59 PM (same local day). Buy only right after a fresh official-feed check, as a limit that fills now or is cancelled (hard rule, not overridable)
  ...
```

Add `--json` for machine-readable output. In mock mode the clock is the snapshot's `as_of` time so the output is repeatable.

## Using it with a real account

1. Copy `config.sample.json` to `config.json` (it is git-ignored) and set `"source": "command"`.
2. Set `get_command` to a script of yours that performs an authenticated, read-only GET and prints the JSON body.
   The gate calls it as `<get_command> /trade-api/v2/markets/TICKER` and similar paths.
3. Wire `order_command` to a script that places one limit order from `TICKER SIDE COUNT PRICE [EXPIRE]` and refuses to
   run without a valid `TRADE_GATE_PASS`.
4. Put your net deposits in `<state>/deposits.json` as `{"net_deposits": 0}` so the drawdown check can adjust for them.
5. Review `rules.json`, then set `execution_enabled` to `true` only after testing end to end with `--check-only`.

Settings can also come from environment variables: `TRADE_GATE_RULES`, `TRADE_GATE_STATE`, `TRADE_GATE_SOURCE`,
`TRADE_GATE_SNAPSHOT`, `TRADE_GATE_GET_CMD`, `TRADE_GATE_ORDER_CMD`, `TRADE_GATE_CONFIG`.

## Layout

```
order_gate.py            entry point
trade_gate/checks.py     every rule; evaluate() is a pure function, easy to unit-test
trade_gate/fees.py       fee math
trade_gate/drawdown.py   deposit-adjusted drawdown pause
trade_gate/broker.py     mock and command-based data sources (read-only)
trade_gate/cli.py        argument parsing, pass file, ledger, logging
rules.json               all thresholds
examples/snapshot.json   synthetic account and markets for tests and dry runs
tests/                   rules, quake, fees and CLI tests
```

## Scope and limits

* Covers buying and the opening side of a trade. Selling and closing is blocked unless a human approval id matches.
  Automatic take-profit and arbitrage ("sure bet") logic from the original private version are not included.
* The gate is only as strong as the path around it. If an agent can call your exchange directly, the gate does not help.
  Route all orders through `order_command` and keep keys out of the agent's reach.
* Fee coefficients, tickers and thresholds are examples. Check them against your venue's current rules.

## License

MIT. See [LICENSE](LICENSE).
