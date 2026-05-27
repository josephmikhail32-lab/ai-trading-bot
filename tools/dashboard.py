"""
Trading bot dashboard — MT5-style. Big number, equity curve, recent trades.
Read-only, auto-refreshes every 30s.
"""
import os
import sys
import sqlite3
from datetime import datetime, timedelta

import streamlit as st
import pandas as pd
import plotly.graph_objects as go

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

st.set_page_config(page_title="Trading HUD", page_icon="📈",
                   layout="wide", initial_sidebar_state="collapsed")

st.markdown(
    """<meta http-equiv="refresh" content="30">
    <style>
    .big-pnl {
        font-size: 88px; font-weight: 800; line-height: 1.0;
        margin: 0; padding: 0; letter-spacing: -2px;
    }
    .pnl-green { color: #16a34a; }
    .pnl-red   { color: #dc2626; }
    .pnl-grey  { color: #6b7280; }
    .label {
        font-size: 13px; color: #6b7280; text-transform: uppercase;
        letter-spacing: 1px; margin-bottom: 4px;
    }
    .sub-num {
        font-size: 28px; font-weight: 700; line-height: 1.1;
    }
    [data-testid="stHeader"] { display: none; }
    .block-container { padding-top: 1rem; padding-bottom: 0; }
    </style>""",
    unsafe_allow_html=True,
)


def _conn():
    return sqlite3.connect(config.DB_PATH)


@st.cache_data(ttl=15)
def alpaca_account():
    try:
        from core.executor import get_client
        a = get_client().get_account()
        return {
            "ok": True,
            "cash": float(a.cash),
            "equity": float(a.equity),
            "buying_power": float(a.buying_power),
            "last_equity": float(getattr(a, "last_equity", a.equity)),
        }
    except Exception as e:
        return {"ok": False, "err": str(e)}


@st.cache_data(ttl=15)
def alpaca_positions():
    try:
        from core.executor import get_open_positions
        return get_open_positions()
    except Exception:
        return []


def closed_trades_df():
    c = _conn()
    df = pd.read_sql_query(
        "SELECT ticker, strategy, qty, entry_price, exit_price, pnl, "
        "r_multiple, outcome, entry_ts, exit_ts, exit_reason "
        "FROM trade_outcomes WHERE outcome != 'open' AND pnl IS NOT NULL "
        "ORDER BY exit_ts ASC",
        c,
    )
    if not df.empty:
        df["exit_ts"] = pd.to_datetime(df["exit_ts"])
        df["entry_ts"] = pd.to_datetime(df["entry_ts"])
        df["cumulative_pnl"] = df["pnl"].cumsum()
    return df


# ─── Header KPIs ───────────────────────────────────────────────────────────
acct = alpaca_account()
positions = alpaca_positions()
trades = closed_trades_df()

# Use Alpaca's own numbers — they're the ground truth for paper account P&L.
# last_equity = yesterday's close; equity = right now. Difference = today's session.
# All-time = equity - $100,000 starting paper balance.
PAPER_STARTING_EQUITY = 100_000.0
unrealized = sum(float(p.get("unrealized_pl", 0)) for p in positions)
if acct.get("ok"):
    session_pnl = acct["equity"] - acct["last_equity"]
    all_time_pnl = acct["equity"] - PAPER_STARTING_EQUITY
    realized_today = session_pnl - unrealized
else:
    session_pnl = 0.0
    all_time_pnl = 0.0
    realized_today = 0.0
total_realized_pnl = float(trades["pnl"].sum()) if not trades.empty else 0.0

# BIG PROFIT NUMBER
pnl_class = "pnl-green" if session_pnl > 0 else "pnl-red" if session_pnl < 0 else "pnl-grey"
sign = "+" if session_pnl >= 0 else ""

col_pnl, col_kpi = st.columns([3, 4])
with col_pnl:
    st.markdown('<div class="label">ALL-TIME PAPER P&L (vs $100k starting balance)</div>',
                unsafe_allow_html=True)
    at_class = "pnl-green" if all_time_pnl > 0 else "pnl-red" if all_time_pnl < 0 else "pnl-grey"
    at_sign = "+" if all_time_pnl >= 0 else ""
    st.markdown(f'<p class="big-pnl {at_class}">{at_sign}${all_time_pnl:,.2f}</p>',
                unsafe_allow_html=True)
    st.caption(
        f"Today session: ${session_pnl:+,.2f}   "
        f"|   Realized today: ${realized_today:+,.2f}   "
        f"|   Open unrealized: ${unrealized:+,.2f}"
    )

with col_kpi:
    if acct.get("ok"):
        c1, c2, c3 = st.columns(3)
        c1.markdown('<div class="label">Equity</div>', unsafe_allow_html=True)
        c1.markdown(f'<div class="sub-num">${acct["equity"]:,.0f}</div>', unsafe_allow_html=True)
        c2.markdown('<div class="label">Cash</div>', unsafe_allow_html=True)
        c2.markdown(f'<div class="sub-num">${acct["cash"]:,.0f}</div>', unsafe_allow_html=True)
        c3.markdown('<div class="label">Open Positions</div>', unsafe_allow_html=True)
        c3.markdown(f'<div class="sub-num">{len(positions)}</div>', unsafe_allow_html=True)
    else:
        st.error(f"Alpaca connection failed: {acct.get('err')}")

st.divider()

# ─── Equity curve chart ────────────────────────────────────────────────────
chart_col, side_col = st.columns([5, 2])

with chart_col:
    st.markdown('<div class="label">Equity curve (cumulative realized P&L)</div>',
                unsafe_allow_html=True)
    if not trades.empty and len(trades) >= 1:
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=trades["exit_ts"],
            y=trades["cumulative_pnl"],
            mode="lines+markers",
            line=dict(color="#16a34a" if total_realized_pnl >= 0 else "#dc2626", width=2.5),
            marker=dict(size=5),
            fill="tozeroy",
            fillcolor="rgba(22,163,74,0.08)" if total_realized_pnl >= 0 else "rgba(220,38,38,0.08)",
            hovertemplate="%{x|%b %d %H:%M}<br>Cumulative: $%{y:.2f}<extra></extra>",
        ))
        fig.add_hline(y=0, line=dict(color="#9ca3af", width=1, dash="dot"))
        fig.update_layout(
            height=340, margin=dict(l=10, r=10, t=10, b=10),
            xaxis=dict(showgrid=False, title=""),
            yaxis=dict(title="Cumulative P&L ($)",
                       gridcolor="rgba(0,0,0,0.05)",
                       tickformat="$,.0f"),
            plot_bgcolor="white",
            showlegend=False,
        )
        st.plotly_chart(fig, use_container_width=True)
    else:
        st.info("No closed trades yet. Equity curve will appear once trades start closing.")

with side_col:
    st.markdown('<div class="label">Win / Loss</div>', unsafe_allow_html=True)
    if not trades.empty:
        wins = int((trades["pnl"] > 0).sum())
        losses = int((trades["pnl"] < 0).sum())
        breakeven = int((trades["pnl"] == 0).sum())
        total = wins + losses + breakeven
        win_rate = wins / total * 100 if total else 0

        fig = go.Figure(go.Pie(
            labels=["Wins", "Losses", "Breakeven"],
            values=[wins, losses, breakeven],
            hole=0.65,
            marker=dict(colors=["#16a34a", "#dc2626", "#9ca3af"]),
            textinfo="value",
        ))
        fig.update_layout(
            height=200, margin=dict(l=0, r=0, t=10, b=0),
            showlegend=False,
            annotations=[dict(text=f"{win_rate:.0f}%<br>WIN", showarrow=False,
                              font=dict(size=20, color="#111"))],
        )
        st.plotly_chart(fig, use_container_width=True)

        avg_win = float(trades[trades["pnl"] > 0]["pnl"].mean()) if wins else 0
        avg_loss = float(trades[trades["pnl"] < 0]["pnl"].mean()) if losses else 0
        st.caption(f"Total trades: **{total}**")
        st.caption(f"Avg win: **${avg_win:+.2f}**")
        st.caption(f"Avg loss: **${avg_loss:+.2f}**")
        st.caption(f"Best: **${trades['pnl'].max():+.2f}**  Worst: **${trades['pnl'].min():+.2f}**")
    else:
        st.caption("No trades to chart yet.")

st.divider()

# ─── Positions + Recent trades ────────────────────────────────────────────
pos_col, trade_col = st.columns([1, 1])

with pos_col:
    st.markdown('<div class="label">Open positions</div>', unsafe_allow_html=True)
    if positions:
        pdf = pd.DataFrame(positions)
        # Keep just the columns that matter
        keep = [c for c in ["ticker", "side", "qty", "avg_entry_price",
                            "current_price", "unrealized_pl", "unrealized_plpc"]
                if c in pdf.columns]
        st.dataframe(pdf[keep], use_container_width=True, hide_index=True)
    else:
        st.info("No open positions.")

with trade_col:
    st.markdown('<div class="label">Last 10 closed trades</div>', unsafe_allow_html=True)
    if not trades.empty:
        recent = trades.tail(10).iloc[::-1].copy()
        recent["pnl"] = recent["pnl"].apply(lambda v: f"${v:+,.2f}")
        recent["entry"] = recent["entry_price"].apply(lambda v: f"${v:,.2f}")
        recent["exit"] = recent["exit_price"].apply(lambda v: f"${v:,.2f}")
        recent["when"] = recent["exit_ts"].dt.strftime("%m/%d %H:%M")
        st.dataframe(recent[["when", "ticker", "strategy", "entry", "exit", "pnl", "outcome"]],
                     use_container_width=True, hide_index=True)
    else:
        st.info("No closed trades yet.")

st.caption(
    f"Auto-refresh every 30s   •   {datetime.now().strftime('%I:%M:%S %p')}   •   "
    f"PAPER_MODE={config.PAPER_MODE}   •   "
    f"crypto={'ON' if config.CRYPTO_AGENT_ENABLED else 'OFF'}"
)
