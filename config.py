import os
from dotenv import load_dotenv

load_dotenv()

# --- Mode ---
PAPER_MODE = True  # Set to False to go live

# --- Alpaca ---
ALPACA_KEY = os.getenv("ALPACA_KEY", "")
ALPACA_SECRET = os.getenv("ALPACA_SECRET", "")
ALPACA_BASE_URL = (
    "https://paper-api.alpaca.markets" if PAPER_MODE
    else "https://api.alpaca.markets"
)

# --- Groq (free AI brain) ---
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = "llama-3.3-70b-versatile"        # main decision model (entries/exits)
GROQ_MODEL_LIGHT = "llama-3.1-8b-instant"     # chat + narration (cheaper, higher rate limit)

# --- Gemini (smart-tier with fresher cutoff ~early 2025) ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# --- Cerebras (Llama 3.3 70B on dedicated inference HW — very fast, generous free RPD) ---
CEREBRAS_API_KEY = os.getenv("CEREBRAS_API_KEY", "")

# --- Finnhub (per-ticker news + sentiment, replaces Cloudflare-blocked Stocktwits) ---
# Free tier: 60 calls/min. Get a key at finnhub.io/register (free, just needs email).
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "")

# --- FRED (Federal Reserve macro data — free) ---
FRED_API_KEY = os.getenv("FRED_API_KEY", "")

# --- Risk Controls (hard limits — not AI-adjustable) ---
MAX_POSITION_PCT = 0.02       # 2% of account per trade
MAX_OPEN_POSITIONS = 3        # market agent cap
DAILY_LOSS_LIMIT_PCT = 0.03   # 3% daily loss → halt all agents
MARKET_CLOSE_BUFFER_MIN = 5   # stop trading 5 min before close

# --- Learning / Self-Improvement ---
MIN_CONFIDENCE = 0.62         # lowered from 0.70 — 0.70 was filtering out clean setups in slow markets; chart_reader + R/R + Kelly sizing still gate downstream
USE_CALIBRATED_CONFIDENCE = True  # let actual paper results raise/lower threshold
USE_KELLY_SIZING = True       # size positions by Kelly fraction of MAX_POSITION_PCT
INJECT_LESSONS = True         # feed past lessons into AI prompts
STRATEGY_PAUSE_AFTER_LOSSES = 3  # consecutive losses before strategy pause
STRATEGY_PAUSE_HOURS = 2      # how long to pause a struggling strategy

# --- Timezone ---
MARKET_TZ = "America/New_York"

# --- State DB ---
DB_PATH = "state.db"

# --- Research ---
RESEARCH_INTERVAL_MIN = 30
WATCHLIST_SIZE = 12

# --- Bitcoin Paper ---
BTC_PAPER_CAPITAL = 10_000.0  # simulated BTC capital in USD
BTC_CHECK_INTERVAL_MIN = 30   # bumped from 15 to conserve Groq daily token budget

# Set False to keep the crypto agent (BTC/ETH/etc) offline. Used when AI token
# budget is exhausted and we want every remaining token to go to equities at the
# US open. Flip back to True to resume 24/7 crypto trading.
CRYPTO_AGENT_ENABLED = False

# --- Crypto Hard Exits (evaluated EVERY cycle before Groq) ---
# Alpaca crypto doesn't support bracket orders, so we enforce these in Python.
# These run deterministically — they don't ask the AI, they just exit when hit.
CRYPTO_STOP_LOSS_PCT = 2.0       # hard exit if down this % from entry
CRYPTO_TRAIL_TRIGGER_PCT = 1.5   # once profit reaches this %, start trailing stop
CRYPTO_TRAIL_DISTANCE_PCT = 1.5  # trail keeps stop this % below the high water mark
# No hard take-profit ceiling. The trail handles profit-taking automatically:
# if the move keeps running we ride it, if it reverses we lock in gains.

# --- Telegram Alerts ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Massive (residential proxy / web data) ---
MASSIVE_API_KEY = os.getenv("MASSIVE_API_KEY", "")
