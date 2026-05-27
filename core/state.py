import sqlite3
import json
from datetime import datetime
from contextlib import contextmanager
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

@contextmanager
def _conn():
    con = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()

def init_db():
    with _conn() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS watchlist (
                ticker TEXT NOT NULL,
                score REAL DEFAULT 0,
                source TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (ticker)
            );

            CREATE TABLE IF NOT EXISTS daily_plan (
                date TEXT PRIMARY KEY,
                tickers TEXT,
                bias TEXT,
                priorities TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT NOT NULL,
                ticker TEXT NOT NULL,
                action TEXT NOT NULL,
                qty REAL,
                price REAL,
                pnl REAL DEFAULT 0,
                timestamp TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS btc_position (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                side TEXT,
                entry_price REAL,
                qty REAL,
                unrealized_pnl REAL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS strategy_scores (
                strategy TEXT PRIMARY KEY,
                win_rate REAL,
                avg_r REAL,
                max_dd REAL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT NOT NULL,
                message TEXT NOT NULL,
                level TEXT DEFAULT 'INFO',
                timestamp TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS halt (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active INTEGER DEFAULT 0,
                reason TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trade_outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT NOT NULL,
                ticker TEXT NOT NULL,
                strategy TEXT,
                entry_price REAL,
                exit_price REAL,
                qty REAL,
                pnl REAL,
                r_multiple REAL,
                entry_confidence REAL,
                entry_reasoning TEXT,
                exit_reason TEXT,
                context_json TEXT,
                entry_ts TEXT,
                exit_ts TEXT,
                outcome TEXT
            );

            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy TEXT,
                ticker TEXT,
                outcome TEXT,
                lesson TEXT NOT NULL,
                tags TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS strategy_live_stats (
                strategy TEXT PRIMARY KEY,
                paper_wins INTEGER DEFAULT 0,
                paper_losses INTEGER DEFAULT 0,
                paper_avg_r REAL DEFAULT 0,
                paper_total_pnl REAL DEFAULT 0,
                consecutive_losses INTEGER DEFAULT 0,
                paused_until TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS confidence_calibration (
                bucket TEXT PRIMARY KEY,
                wins INTEGER DEFAULT 0,
                losses INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            );
        """)

def log(agent: str, message: str, level: str = "INFO"):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT INTO agent_logs (agent, message, level, timestamp) VALUES (?, ?, ?, ?)",
            (agent, message, level, ts)
        )
    print(f"[{ts}] [{level}] [{agent}] {message}")

def is_halted() -> bool:
    with _conn() as con:
        row = con.execute("SELECT active FROM halt WHERE id = 1").fetchone()
        return bool(row and row["active"])

def set_halt(reason: str):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO halt (id, active, reason, updated_at) VALUES (1, 1, ?, ?)",
            (reason, ts)
        )

def clear_halt():
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO halt (id, active, reason, updated_at) VALUES (1, 0, NULL, ?)",
            (ts,)
        )

def set_watchlist(items: list[dict]):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute("DELETE FROM watchlist")
        for item in items:
            con.execute(
                "INSERT OR REPLACE INTO watchlist (ticker, score, source, updated_at) VALUES (?, ?, ?, ?)",
                (item["ticker"], item.get("score", 0), item.get("source", ""), ts)
            )

def get_watchlist() -> list[str]:
    with _conn() as con:
        rows = con.execute("SELECT ticker FROM watchlist ORDER BY score DESC").fetchall()
        return [r["ticker"] for r in rows]

def set_daily_plan(date: str, tickers: list, bias: str, priorities: str):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO daily_plan (date, tickers, bias, priorities, updated_at) VALUES (?, ?, ?, ?, ?)",
            (date, json.dumps(tickers), bias, priorities, ts)
        )

def get_daily_plan(date: str) -> dict | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM daily_plan WHERE date = ?", (date,)).fetchone()
        if not row:
            return None
        return {
            "date": row["date"],
            "tickers": json.loads(row["tickers"]),
            "bias": row["bias"],
            "priorities": row["priorities"],
        }

def log_trade(agent: str, ticker: str, action: str, qty: float, price: float, pnl: float = 0):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT INTO trades (agent, ticker, action, qty, price, pnl, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (agent, ticker, action, qty, price, pnl, ts)
        )

def get_today_pnl() -> float:
    today = datetime.utcnow().date().isoformat()
    with _conn() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(pnl), 0) as total FROM trades WHERE timestamp LIKE ?",
            (f"{today}%",)
        ).fetchone()
        return row["total"]

def update_btc_position(side: str, entry_price: float, qty: float, unrealized_pnl: float):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO btc_position (id, side, entry_price, qty, unrealized_pnl, updated_at) VALUES (1, ?, ?, ?, ?, ?)",
            (side, entry_price, qty, unrealized_pnl, ts)
        )

def get_btc_position() -> dict | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM btc_position WHERE id = 1").fetchone()
        if not row:
            return None
        return dict(row)

def set_strategy_scores(scores: list[dict]):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        for s in scores:
            con.execute(
                "INSERT OR REPLACE INTO strategy_scores (strategy, win_rate, avg_r, max_dd, updated_at) VALUES (?, ?, ?, ?, ?)",
                (s["strategy"], s["win_rate"], s["avg_r"], s["max_dd"], ts)
            )

def get_strategy_scores() -> list[dict]:
    with _conn() as con:
        rows = con.execute("SELECT * FROM strategy_scores ORDER BY win_rate DESC").fetchall()
        return [dict(r) for r in rows]
