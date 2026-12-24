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

## 3. Compact Neon, then copy the remaining data (one time)

The server (Neon) is the master database; the laptop copy is only a
one-time source. Full broker history (223 trading days, 2.83M rows)
does not fit Neon free 1 GB in the original schema (~427
bytes/broker row, ~1.35 GB with prices) because of redundant indexes
and bigint columns. Compaction keeps every row and brings it to
~217 bytes/broker row (~700 MB total with prices):

1. In Neon, create a backup branch first (Branches -> Create branch,
   name `backup-before-compact`). Delete it after verification to
   save storage.
2. In the same terminal where `TARGET_DATABASE_URL` is set:

```powershell
python manage.py compact_neon
python manage.py compact_neon --yes
python manage.py transfer_to_neon
python manage.py transfer_to_neon --verify
```

`compact_neon` drops redundant indexes, shrinks id/quantity columns
to int, adds one slim `(date, broker)` quantity index, and checks
row counts before/after. `transfer_to_neon` then copies only the
rows Neon is missing (the newest broker days and the small tables).
`--verify` must print `VERIFY OK` with matching counts and the full
broker date range. Do not delete the local database before that,
and keep the Neon backup branch until the live site is checked.

Growth warning: each trading day adds ~12,700 broker rows
(~2.8 MB/day compacted), so free 1 GB headroom (~300 MB) lasts
roughly 3-4 months of daily updates. Before it fills, choose one:
Neon Launch (pay-as-you-go, storage $0.35/GB-month plus compute),
or move Postgres to a free/cheap VM (e.g. Oracle Cloud Always Free
ARM VM with 200 GB block storage; self-managed backups/security),
or archive the oldest broker years. Supabase free (500 MB) is
smaller than Neon free and does not solve this.

## 4. Daily update directly on the server

After verification, daily data goes straight to Neon; nothing new
is stored on the laptop:

```powershell
$env:DATABASE_URL = $env:TARGET_DATABASE_URL
python manage.py daily_update
```

`daily_update` prints which database it is writing to. It must say
`Neon Postgres (server)`; if it warns about LOCAL SQLite, stop and
set `DATABASE_URL` first. The last step precomputes Phase 1
snapshots on Neon, so live pages stay fast.

Create the live admin once, then redeploy in Vercel
(Deployments -> latest -> Redeploy) and open the live site:

```powershell
python manage.py createsuperuser
Remove-Item Env:DATABASE_URL
Remove-Item Env:TARGET_DATABASE_URL
```
