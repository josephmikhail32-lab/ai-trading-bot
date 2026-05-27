"""
Self-learning engine. Records every trade with full context, generates
post-mortems on losses via Groq, surfaces relevant lessons for future trades,
and maintains rolling strategy performance stats.
"""
import json
from datetime import datetime, timedelta
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import _conn, log

AGENT = "learning"


def _bucket(conf: float) -> str:
    if conf >= 0.85: return "very_high"
    if conf >= 0.70: return "high"
    if conf >= 0.55: return "medium"
    if conf >= 0.40: return "low"
    return "very_low"


def record_entry(agent: str, ticker: str, strategy: str, entry_price: float,
                 qty: float, confidence: float, reasoning: str, context: dict) -> int:
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        cur = con.execute(
            """INSERT INTO trade_outcomes
            (agent, ticker, strategy, entry_price, qty, entry_confidence,
             entry_reasoning, context_json, entry_ts, outcome)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')""",
            (agent, ticker, strategy, entry_price, qty, confidence,
             reasoning, json.dumps(context), ts)
        )
        return cur.lastrowid


def record_exit(trade_id: int, exit_price: float, exit_reason: str,
                stop_pct: float = 1.5) -> dict:
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM trade_outcomes WHERE id = ?", (trade_id,)
        ).fetchone()
        if not row:
            return {}

        entry = row["entry_price"]
        qty = row["qty"]
        pnl = (exit_price - entry) * qty
        risk_per_share = entry * (stop_pct / 100)
        r_multiple = (exit_price - entry) / risk_per_share if risk_per_share else 0
        outcome = "win" if pnl > 0 else "loss" if pnl < 0 else "breakeven"

        con.execute(
            """UPDATE trade_outcomes
            SET exit_price = ?, exit_reason = ?, pnl = ?, r_multiple = ?,
                exit_ts = ?, outcome = ?
            WHERE id = ?""",
            (exit_price, exit_reason, pnl, r_multiple, ts, outcome, trade_id)
        )

        result = {
            "id": trade_id,
            "ticker": row["ticker"],
            "strategy": row["strategy"],
            "entry": entry,
            "exit": exit_price,
            "pnl": pnl,
            "r_multiple": r_multiple,
            "outcome": outcome,
            "confidence": row["entry_confidence"],
            "reasoning": row["entry_reasoning"],
            "context": json.loads(row["context_json"]) if row["context_json"] else {},
        }

    _update_live_stats(result["strategy"], outcome, r_multiple, pnl)
    _update_confidence_calibration(result["confidence"], outcome)

    if outcome == "loss":
        try:
            _generate_lesson(result)
        except Exception as e:
            log(AGENT, f"Lesson generation failed for trade {trade_id}: {e}", "WARN")

    return result


def _update_live_stats(strategy: str, outcome: str, r: float, pnl: float):
    if not strategy:
        return
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM strategy_live_stats WHERE strategy = ?", (strategy,)
        ).fetchone()
        if not row:
            wins = 1 if outcome == "win" else 0
            losses = 1 if outcome == "loss" else 0
            cons = 1 if outcome == "loss" else 0
            con.execute(
                """INSERT INTO strategy_live_stats
                (strategy, paper_wins, paper_losses, paper_avg_r,
                 paper_total_pnl, consecutive_losses, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (strategy, wins, losses, r, pnl, cons, ts)
            )
        else:
            wins = row["paper_wins"] + (1 if outcome == "win" else 0)
            losses = row["paper_losses"] + (1 if outcome == "loss" else 0)
            total = wins + losses
            new_avg_r = (row["paper_avg_r"] * (total - 1) + r) / total if total else 0
            new_pnl = row["paper_total_pnl"] + pnl
            cons = row["consecutive_losses"] + 1 if outcome == "loss" else 0
            paused_until = None
            if cons >= 3:
                paused_until = (datetime.utcnow() + timedelta(hours=2)).isoformat()
                log(AGENT, f"Strategy {strategy} paused 2 hours after {cons} losses in a row", "WARN")
            con.execute(
                """UPDATE strategy_live_stats
                SET paper_wins = ?, paper_losses = ?, paper_avg_r = ?,
                    paper_total_pnl = ?, consecutive_losses = ?, paused_until = ?,
                    updated_at = ?
                WHERE strategy = ?""",
                (wins, losses, new_avg_r, new_pnl, cons, paused_until, ts, strategy)
            )


def _update_confidence_calibration(confidence: float, outcome: str):
    if confidence is None or outcome == "breakeven":
        return
    bucket = _bucket(confidence)
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM confidence_calibration WHERE bucket = ?", (bucket,)
        ).fetchone()
        if not row:
            wins = 1 if outcome == "win" else 0
            losses = 1 if outcome == "loss" else 0
            con.execute(
                """INSERT INTO confidence_calibration
                (bucket, wins, losses, updated_at) VALUES (?, ?, ?, ?)""",
                (bucket, wins, losses, ts)
            )
        else:
            wins = row["wins"] + (1 if outcome == "win" else 0)
            losses = row["losses"] + (1 if outcome == "loss" else 0)
            con.execute(
                """UPDATE confidence_calibration
                SET wins = ?, losses = ?, updated_at = ? WHERE bucket = ?""",
                (wins, losses, ts, bucket)
            )


def _generate_lesson(trade: dict):
    """Ask Groq to analyze a losing trade and extract a generalizable lesson."""
    from groq import Groq
    client = Groq(api_key=config.GROQ_API_KEY)
    system = (
        "You are a trading coach reviewing a losing paper trade. "
        "Extract ONE actionable lesson to avoid this mistake in the future. "
        "Return ONLY valid JSON: {\"lesson\": \"<one sentence rule>\", "
        "\"tags\": [\"tag1\",\"tag2\"]}. "
        "Tags should be short keywords like: 'high_vix', 'low_volume', 'against_trend', etc."
    )
    user = (
        f"Strategy: {trade['strategy']}\n"
        f"Ticker: {trade['ticker']}\n"
        f"Entry: ${trade['entry']:.2f}\n"
        f"Exit: ${trade['exit']:.2f}\n"
        f"R: {trade['r_multiple']:.2f}\n"
        f"Original confidence: {trade['confidence']:.2f}\n"
        f"Original reasoning: {trade['reasoning']}\n"
        f"Market context at entry: {json.dumps(trade['context'])}"
    )
    resp = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        max_tokens=300,
        temperature=0.2,
    )
    raw = resp.choices[0].message.content.strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        s = raw.find("{"); e = raw.rfind("}") + 1
        parsed = json.loads(raw[s:e])

    lesson = parsed.get("lesson", "")
    tags = ",".join(parsed.get("tags", []))
    if not lesson:
        return
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            """INSERT INTO lessons (strategy, ticker, outcome, lesson, tags, created_at)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (trade["strategy"], trade["ticker"], trade["outcome"], lesson, tags, ts)
        )
    log(AGENT, f"Lesson learned ({trade['strategy']}): {lesson}")


def get_relevant_lessons(strategy: str, ticker: str = None, limit: int = 5) -> list[str]:
    with _conn() as con:
        rows = con.execute(
            """SELECT lesson FROM lessons
            WHERE strategy = ? OR ticker = ?
            ORDER BY id DESC LIMIT ?""",
            (strategy, ticker or "", limit)
        ).fetchall()
        return [r["lesson"] for r in rows]


def is_strategy_paused(strategy: str) -> bool:
    with _conn() as con:
        row = con.execute(
            "SELECT paused_until FROM strategy_live_stats WHERE strategy = ?",
            (strategy,)
        ).fetchone()
        if not row or not row["paused_until"]:
            return False
        try:
            return datetime.fromisoformat(row["paused_until"]) > datetime.utcnow()
        except Exception:
            return False


def get_live_stats() -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM strategy_live_stats ORDER BY paper_total_pnl DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_calibrated_min_confidence() -> float:
    """Returns the lowest confidence bucket that has > 55% win rate in actual paper trades.
    Falls back to config default if not enough data."""
    with _conn() as con:
        rows = con.execute(
            "SELECT bucket, wins, losses FROM confidence_calibration"
        ).fetchall()
    buckets_order = ["very_low", "low", "medium", "high", "very_high"]
    bucket_threshold = {"very_low": 0.0, "low": 0.40, "medium": 0.55, "high": 0.70, "very_high": 0.85}
    best = config.MIN_CONFIDENCE
    for bucket in buckets_order:
        row = next((r for r in rows if r["bucket"] == bucket), None)
        if not row:
            continue
        total = row["wins"] + row["losses"]
        if total < 5:
            continue
        win_rate = row["wins"] / total
        if win_rate > 0.55:
            best = bucket_threshold[bucket]
            break
    return best


def kelly_fraction(strategy: str) -> float:
    """Returns Kelly position-size multiplier based on live strategy stats.
    Capped at 1.0 (use full configured MAX_POSITION_PCT) and floored at 0.25.
    Falls back to 0.5 (half Kelly) if not enough data."""
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM strategy_live_stats WHERE strategy = ?", (strategy,)
        ).fetchone()
    if not row:
        return 0.5
    wins = row["paper_wins"]
    losses = row["paper_losses"]
    total = wins + losses
    if total < 10:
        return 0.5
    p = wins / total
    avg_r = row["paper_avg_r"]
    if avg_r <= 0:
        return 0.25
    # Half-Kelly: f = (p*b - q) / b, where b = avg_r (gain per unit risk), q = 1-p
    b = max(0.1, avg_r)
    f = (p * b - (1 - p)) / b
    f = max(0.25, min(1.0, f * 0.5))
    return f


def blended_strategy_score(strategy: str, backtest_score: float) -> float:
    """Blend backtest win_rate with live paper win_rate.
    Live results weighted higher when there's enough data."""
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM strategy_live_stats WHERE strategy = ?", (strategy,)
        ).fetchone()
    if not row:
        return backtest_score
    wins = row["paper_wins"]
    losses = row["paper_losses"]
    total = wins + losses
    if total < 5:
        return backtest_score
    live_score = wins / total
    live_weight = min(0.7, 0.1 + 0.04 * total)
    return live_score * live_weight + backtest_score * (1 - live_weight)


def get_open_trade_id(ticker: str, strategy: str) -> int | None:
    with _conn() as con:
        row = con.execute(
            """SELECT id FROM trade_outcomes
            WHERE ticker = ? AND strategy = ? AND outcome = 'open'
            ORDER BY id DESC LIMIT 1""",
            (ticker, strategy)
        ).fetchone()
        return row["id"] if row else None


def get_all_open_trades(agent: str = None) -> list[dict]:
    """Return every still-open trade so an agent can rehydrate state after a restart."""
    with _conn() as con:
        if agent:
            rows = con.execute(
                "SELECT * FROM trade_outcomes WHERE outcome = 'open' AND agent = ?",
                (agent,)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM trade_outcomes WHERE outcome = 'open'"
            ).fetchall()
        return [dict(r) for r in rows]


def reconcile_orphan(trade_id: int, exit_price: float, reason: str = "reconcile"):
    """Close out a trade in the learning DB that no longer has a matching broker position."""
    record_exit(trade_id, exit_price, reason, stop_pct=1.5)
