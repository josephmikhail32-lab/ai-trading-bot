"""
Monte Carlo edge-validation on the bot's actual trade history.

Idea (from Hooper-style algo-trading advice, but actually correct here):
  Real edge survives random reshuffling of trade order. Lucky streaks don't.
  Resample N closed trades with replacement, simulate the equity curve T times,
  and look at the distribution of outcomes.

Outputs:
  - Median final PnL across simulations
  - 5th / 95th percentile final PnL
  - Probability of net loss
  - Max drawdown distribution
  - Per-strategy breakdown if --by-strategy

Usage:
  python tools/monte_carlo.py                    # all closed trades, 1000 sims
  python tools/monte_carlo.py --sims 5000        # more sims for tighter CI
  python tools/monte_carlo.py --by-strategy      # break out per strategy
  python tools/monte_carlo.py --min-trades 20    # require N trades to bother
"""
import os
import sys
import random
import sqlite3
import argparse
import statistics
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config


def _load_closed_trades(strategy: str | None = None) -> list[dict]:
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    q = (
        "SELECT ticker, strategy, pnl, r_multiple, entry_ts, exit_ts, outcome "
        "FROM trade_outcomes "
        "WHERE outcome != 'open' AND pnl IS NOT NULL"
    )
    args: tuple = ()
    if strategy:
        q += " AND strategy = ?"
        args = (strategy,)
    rows = con.execute(q, args).fetchall()
    con.close()
    return [dict(r) for r in rows]


def _simulate(trades: list[dict], sims: int) -> dict:
    """Resample trade PnLs with replacement, simulate sims equity curves."""
    pnls = [float(t["pnl"]) for t in trades]
    n = len(pnls)
    final_pnls: list[float] = []
    max_dds: list[float] = []

    for _ in range(sims):
        shuffled = [random.choice(pnls) for _ in range(n)]
        equity = 0.0
        peak = 0.0
        max_dd = 0.0
        for p in shuffled:
            equity += p
            peak = max(peak, equity)
            dd = peak - equity
            max_dd = max(max_dd, dd)
        final_pnls.append(equity)
        max_dds.append(max_dd)

    final_pnls.sort()
    max_dds.sort()
    losses = sum(1 for f in final_pnls if f < 0)

    return {
        "n_trades": n,
        "sims": sims,
        "actual_total_pnl": round(sum(pnls), 2),
        "median_final_pnl": round(statistics.median(final_pnls), 2),
        "pct5_final_pnl": round(final_pnls[max(0, int(sims * 0.05))], 2),
        "pct95_final_pnl": round(final_pnls[min(sims - 1, int(sims * 0.95))], 2),
        "prob_net_loss": round(losses / sims, 3),
        "median_max_dd": round(statistics.median(max_dds), 2),
        "pct95_max_dd": round(max_dds[min(sims - 1, int(sims * 0.95))], 2),
        "win_rate": round(sum(1 for p in pnls if p > 0) / n, 3),
        "avg_win": round(statistics.mean([p for p in pnls if p > 0] or [0]), 2),
        "avg_loss": round(statistics.mean([p for p in pnls if p < 0] or [0]), 2),
    }


def _print_report(strategy_label: str, r: dict) -> None:
    print(f"\n=== {strategy_label} ===")
    print(f"  Trades: {r['n_trades']}  |  Simulations: {r['sims']}")
    print(f"  Win rate: {r['win_rate']*100:.1f}%  "
          f"avg win: ${r['avg_win']}  avg loss: ${r['avg_loss']}")
    print(f"  Actual cumulative PnL: ${r['actual_total_pnl']}")
    print(f"  Monte Carlo distribution of final PnL:")
    print(f"    5th pct  : ${r['pct5_final_pnl']}")
    print(f"    median   : ${r['median_final_pnl']}")
    print(f"    95th pct : ${r['pct95_final_pnl']}")
    print(f"  Probability of net loss over N trades: {r['prob_net_loss']*100:.1f}%")
    print(f"  Max drawdown (median): ${r['median_max_dd']}")
    print(f"  Max drawdown (95th pct, worst case): ${r['pct95_max_dd']}")
    if r["prob_net_loss"] >= 0.30:
        print(f"  VERDICT: edge is FRAGILE — {r['prob_net_loss']*100:.0f}% of "
              f"reshuffled paths lose money. Treat live results with skepticism.")
    elif r["prob_net_loss"] >= 0.10:
        print(f"  VERDICT: edge is MARGINAL — real but thin. Watch for decay.")
    else:
        print(f"  VERDICT: edge looks REAL — only {r['prob_net_loss']*100:.0f}% "
              f"of resampled paths lose money.")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--sims", type=int, default=1000)
    p.add_argument("--min-trades", type=int, default=10,
                   help="Skip groups with fewer than this many trades")
    p.add_argument("--by-strategy", action="store_true",
                   help="Run a separate Monte Carlo per strategy")
    args = p.parse_args()

    all_trades = _load_closed_trades()
    if not all_trades:
        print("No closed trades in DB yet. Trade some first.")
        return

    if args.by_strategy:
        by_strat: dict[str, list[dict]] = defaultdict(list)
        for t in all_trades:
            by_strat[t["strategy"] or "unknown"].append(t)
        # Always do an overall pass first
        _print_report("ALL STRATEGIES", _simulate(all_trades, args.sims))
        for strat, trades in sorted(by_strat.items(), key=lambda x: -len(x[1])):
            if len(trades) < args.min_trades:
                print(f"\n=== {strat} === skipped ({len(trades)} trades, need {args.min_trades})")
                continue
            _print_report(strat, _simulate(trades, args.sims))
    else:
        _print_report("ALL STRATEGIES", _simulate(all_trades, args.sims))


if __name__ == "__main__":
    main()
