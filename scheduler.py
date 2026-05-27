from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz
import sys, os
sys.path.insert(0, os.path.dirname(__file__))
import config
from core.state import log, init_db

ET = pytz.timezone(config.MARKET_TZ)


def build_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=ET)

    # Pre-market: 6:00 AM ET Monday–Friday
    from agents.premarket_agent import run as premarket_run
    scheduler.add_job(
        premarket_run,
        CronTrigger(day_of_week="mon-fri", hour=6, minute=0, timezone=ET),
        id="premarket",
        name="Pre-market agent",
        replace_existing=True,
    )

    # Strategy research: 8:00 PM ET every night
    from agents.strategy_agent import run as strategy_run
    scheduler.add_job(
        strategy_run,
        CronTrigger(hour=20, minute=0, timezone=ET),
        id="strategy",
        name="Strategy research agent",
        replace_existing=True,
    )

    log("scheduler", "Scheduler built: premarket @ 6:00 AM ET | strategy @ 8:00 PM ET")
    return scheduler
