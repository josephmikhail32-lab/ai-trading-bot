# Historical Market Context (last 24 months, curated)

This file is injected into every Groq decision prompt so the AI has price-history awareness
when evaluating setups. Update this file as significant events happen — the trading agent
will re-read it on every signal call (no restart required).

Last manual update: 2026-05-26

## Macro regime (rolling)

- **2024-Q2 to 2024-Q4**: Fed funds 5.25-5.50%, sticky inflation, "higher for longer" narrative.
  10yr ranged 3.85-4.70%. DXY 100-107. VIX mostly 12-16, two spikes to 30+ on yen carry unwind
  (Aug 2024) and election uncertainty (Oct 2024).
- **2024-09**: Fed begins cutting cycle. First 50bps cut surprised markets. Risk-on tone resumes.
- **2024-11**: US election clears, "Trump trade" narrative drives small-caps, banks, energy.
- **2025-Q1 to 2025-Q2**: Tariff uncertainty hits MAG7 and chip stocks. Multiple 5%+ single-day
  drops in NVDA/AMD on tariff/export-control headlines. 10yr touched 4.80%, then back to 4.20%
  on growth concerns.
- **2025-Q3 to 2026-Q1**: AI infrastructure build-out continues but with more discrimination —
  hyperscaler capex revisions move the whole AI complex on each earnings cycle.
- **2026-Q1 to present**: VIX has been 14-22 range with occasional spikes on CPI/FOMC days.
  Macro = "data-dependent chop." No clean trend regime currently.

## Major tickers and known moves to remember

### NVDA
- 2024-Q1 to Q3: monster run from ~$45 (split-adjusted) to $140+ on Blackwell hype
- 2024-08-30: -10% day on guidance disappointment
- 2025-Q1: -20% drawdown on DeepSeek news + tariff fears
- 2025-Q2-Q3: recovery to new highs on hyperscaler capex re-acceleration
- Earnings always a binary event. Premarket gap typically holds intraday.
- IV crush after earnings is severe — short premium has worked

### AMD
- Trailed NVDA most of 2024 despite MI300 launch
- 2024-10: +10% day on MI300X cloud wins
- 2025-Q2: -30% drawdown on guidance cut + market share concerns vs NVDA
- 2025-Q4: AI infrastructure tailwind plus client/server CPU resurgence drove rally
- Has been more volatile than NVDA recently. Tends to over-react both directions.
- Often whipsaws around NVDA earnings — moves 3-5% sympathy

### TSLA
- 2024: range-bound $180-280 most of year
- 2024-11 to 2025-Q1: massive election rally to $480+ then -50% drawdown
- 2025-Q2-Q4: Cybercab launch + FSD upgrade cycle drove recovery
- Highly headline-driven. Musk tweet risk is real. Avoid trading around 280E or X drama.
- Robotaxi launches and FSD subscription numbers are the durable catalysts now.

### MAG7 generally (AAPL, MSFT, META, GOOGL, AMZN)
- 2024-Q3: AI capex narrative drove all 7 higher
- 2025-Q1: tariff selloff hit all simultaneously, MSFT and META least damaged
- META has been the strongest fundamental story (ad rebound + AI moat from Llama)
- AAPL has lagged the group since 2024 — iPhone cycle weakness + China share loss
- GOOGL: Search disruption narrative weighs but ad business remains strong
- Earnings reactions have polarized — surprises move stocks 8-15% routinely

### USO (United States Oil Fund — Joseph's pinned ticker)
- Tracks front-month WTI futures
- 2024: ranged $70-85 most of year
- 2024-10: spike on Israel-Iran tensions to $90, then mean-reverted
- 2025-Q1: -15% drop on OPEC+ supply increase decision
- 2025-Q2-Q3: range $65-78
- 2025-Q4 to 2026-Q1: another OPEC tension cycle, USO has been choppy 65-80
- Highly correlated to: OPEC headlines, US crude inventory print (Wednesday 10:30 AM ET),
  Middle East geopolitics, USD strength (DXY)
- Volatile around FOMC because of rate impact on USD
- IV is moderate — options pricing usually reasonable
- WATCH for: OPEC+ meeting Thursdays, EIA inventory Wednesdays, hurricane season in Q3,
  any Middle East flare-up

### SPY / QQQ (index tracking)
- 2024 SPY total return ~25%. 2025 was more like 8-12% with high intra-year drawdowns.
- QQQ outperformance vs SPY narrowed in 2025 as breadth improved
- Election Nov 2024 caused +5% week, then chop through year-end
- 2025-04: -10% peak-to-trough on tariff shock then full recovery in 6 weeks
- Both gap up overnight more often than down — fade pre-market gaps with caution

## Crypto context

### BTC
- 2024-01: Spot ETF approval — BTC $42k. Drove rally to $73k by March.
- 2024-04: Halving event. Sideways for months after.
- 2024-11: Post-election rally to $108k by year end.
- 2025-Q1: -40% drawdown to $66k on macro fears
- 2025-Q3: recovery rally back to $90k+
- 2025-Q4: ATH cycle higher, hit $115k
- 2026-Q1: consolidation $75-90k range
- Historically BTC follows ETH for ~6-week lag at major turning points
- Weekend liquidity thinner = wider spreads, fakeouts common Saturday/Sunday
- FOMC days move crypto more than equities sometimes (rate path matters for risk assets)

### ETH
- Lagged BTC most of 2024-2025
- ETF approval July 2024 was a "sell the news" event
- L2 narrative has consolidated value capture but ETH price didn't fully reflect that
- ETH/BTC ratio at multi-year lows for much of 2025

## Patterns Joseph's bot should respect

1. **Wednesday 10:30 AM ET = EIA Crude Inventory release.** Don't enter USO 30 min before.
2. **CPI day (monthly, second Tuesday usually) = high volatility 8:30 AM ET.** Avoid 8:00-9:00 AM stock entries on CPI days.
3. **FOMC days (every ~6 weeks) = 2:00 PM ET decision, 2:30 PM ET presser.** Most professional traders flatten before 2 PM. Bot should halt new entries 1-3 PM ET on FOMC days.
4. **NVDA earnings = whole semi complex moves.** Don't enter AMD or other chip names the day of NVDA earnings unless you're trading the binary.
5. **Friday afternoon (after 3 PM ET)** has often been "weekend hedge" selling. Less reliable signals.
6. **Premarket gaps > 3%** statistically fade more often than continue. Default to skip ORB if gap > 3%.

## How to use this context

When you (the AI) see a setup on a name listed above, mentally check:
- Is this consistent with the recent regime above?
- Are we near a known catalyst window?
- Has this ticker been chopping or trending?
- If volatility is regime-shifted (higher VIX than baseline), tighten stops or skip.

If a name is NOT in this file, treat it as standard — no historical bias.

Do NOT cite this file in your responses to the user. Use it silently as background context.
