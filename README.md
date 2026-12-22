# NEPSE Intelligence Pro — Alex NepseStrategyLab

Personal after-close NEPSE analysis webapp. Python/Django calculates evidence; Muse AI layer explains decisions from that evidence only. No profit is guaranteed.

## Run locally
```powershell
cd D:\Desktop\NepseStrategyLab\nepse_lab
..\venv\Scripts\Activate.ps1
python manage.py migrate
python manage.py daily_update
python manage.py runserver
```
Open http://127.0.0.1:8000/

## Phase 1 upgrade added 2026-12-22
- Fixed scanner Top-3 loop indentation so every result is evaluated, removed duplicate imports, converted requirements.txt from UTF-16 to UTF-8, added .gitignore.
- Modern dark dashboard/navigation with Broker Zone, Premium Scanners, Share Information, News/Events, Case Studies and Muse AI cards. Planned/data-needed features are labelled, not faked.
- Broker Zone page: 5/10/20/30-day broker net flow, persistence and rotation from stored BrokerDailySummary.
- `market/fake_flow.py`: contract buckets, broker-pair/cross concentration, raw vs suspicious bulk vs adjusted genuine net flow (bulk >2000 weighted 0.25, excluding-bulk comparison), suspicious-verify labels.
- News/Events: `MarketEvent` model/admin/page for monetary policy, budget bhashan, AGM, dividend, results, rights, company/macro/sector events with verified vs rumour flag. No fake events seeded.
- Muse AI layer: `market/ai_decision.py` structured evidence + rule-based Buy Watch/Wait/Avoid explanation, integrated into Scanner Top 3 and AI Signals page. External AI API key, if later used, must be in environment variable `AI_API_KEY` or `OPENROUTER_API_KEY`, never in code/GitHub/chat.
- Case Studies page: NFS and NABBC lessons, HATHY pending.
- Future Boom Candidates page: sleeping/waking/breakout probability list with trade plan and AI warning.

## Data limitations / next phases
- Contract-level floorsheet import is pending, so Broker Zone adjusted genuine flow is not shown from DB yet; fake-flow module is ready/tested for contract data.
- BO-to-BO transfer check needs verified broker-holding change data.
- Sector rotation, fundamentals, dividends, mutual funds and market depth need verified free data sources.
- Backtest + paper trade 4–6 weeks before real-money trust. Top 3 may stay empty on no-trade days.

## Dashboard cards fix

Every dashboard card is now a whole-card clickable link. Dedicated pages:
`/fake-flow/`, `/bo-to-bo/`, `/broker-heatmap/`, `/ipo-strategy/`,
`/breakout-scanner/`, `/sector-fundamentals/`, `/dividends-mutual-funds/`.
Pages use stored scanner/broker/event data where available and clearly label
contract-level, holding-change, sector/fundamental and dividend/mutual-fund
data that still needs a verified import. No such data is invented.
