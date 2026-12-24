# Deploy on Vercel + Neon Postgres

Live site must use Neon Postgres. SQLite (`db.sqlite3`) is only for
local development: it is not in Git and Vercel cannot open it
(`unable to open database file`, HTTP 500).

## 1. Create/connect Neon in Vercel

Vercel project -> Storage -> Create Database -> Neon -> create and
connect it to the `nepse-strategy` project. Vercel adds
`DATABASE_URL` and/or `POSTGRES_URL` environment variables
automatically. Never paste the connection string in chat or commit it.

Also confirm these Vercel environment variables exist:
`SECRET_KEY` (new value, not the old one from Git history),
`DEBUG=False`, `ALLOWED_HOSTS=nepse-strategy.vercel.app,.vercel.app`.

## 2. Apply this patch, commit, push

```powershell
git apply "C:\Users\Lenovo\Documents\Downloads\Nepse-Neon-Postgres-Deploy.patch"
python -m pip install -r requirements.txt
python manage.py test market
git add .gitignore requirements.txt vercel.json DEPLOY.md nepse_lab market
git commit -m "Use Neon Postgres on Vercel"
git push
```

Do not add `db.sqlite3` or `__pycache__` to Git. To stop tracking
already-committed cache files once:

```powershell
git rm -r --cached --ignore-unmatch market/__pycache__ nepse_lab/__pycache__
```

## 3. Copy local data to Neon (from the laptop)

Copy the Neon connection string from Vercel/Neon into a PowerShell
environment variable in the same terminal. Do not send it to anyone.

```powershell
$env:TARGET_DATABASE_URL = "PASTE_NEON_CONNECTION_STRING_HERE"
python manage.py transfer_to_neon --dry-run
python manage.py transfer_to_neon --migrate
```

The transfer is chunked and resumable: if it stops, run the same
command again. It copies companies, prices, brokers, broker
summaries, predictions, holdings, events and snapshots. It does not
copy users/sessions.

Note: 2.8M broker-summary rows on a free Neon plan may exceed free
storage. If Neon rejects rows for storage, transfer a shorter broker
history first and upgrade/reduce later; prices and recent broker data
are the priority for the live site.

## 4. Precompute against Neon, create admin, redeploy

```powershell
$env:DATABASE_URL = $env:TARGET_DATABASE_URL
python manage.py migrate
python manage.py precompute_phase1
python manage.py createsuperuser
Remove-Item Env:DATABASE_URL
Remove-Item Env:TARGET_DATABASE_URL
```

Then redeploy in Vercel (Deployments -> latest -> Redeploy) and open
the live site. Pages read precomputed snapshots, so they stay fast;
heavy aggregation runs only in `daily_update`/`precompute_phase1`.
