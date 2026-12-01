# bloom 2.0

Off campus code :PEB8FM

Grow a flower from a word, photograph it with the look of an old camera, layer it in a scrapbook, share it live in Bloom Chat, and collaborate with friends.

Bloom started as a Python Turtle program (`legacy/bloom_turtle.py`, kept intact). The `"classic"` petal style preserves the exact Python Turtle geometry, rings, stem arcs, leaves, and floating hearts — alongside Bloom 2.0 creative and social upgrades.

| Feature | What it does |
| --- | --- |
| **01 · Flower Studio 2.0** | Type any word; pick **7 word shapes**, **6 petal curves** (`classic`, `rounded`, `tulip`, `daisy`, `lotus`, `heart`), curated **Studio color palettes**, optional **dedication messages & signatures**, SVG/PNG/`.bloom.json` export, and re-editing from journal entries. |
| **02 · Bloom Cam 2.0** | Camera or photo upload, **multi-flower layers** (add/move/resize/rotate/remove), **non-destructive Crop** (`Free`, `1:1`, `4:5`, `3:4`, `16:9`), **Photo Strip (4)** & **Contact Sheet (6)** booth modes, MediaPipe hand tracking, and 10 analog film filters. |
| **03 · Journal & Scrapbook** | Save creations locally (`IndexedDB`) or synced to your account; search, filter, albums, emoji reactions, soft-delete **Trash & Restore**, and the multi-layer **Scrapbook Studio** (papers, photos, flowers, stickers, notes, freehand ink brush). |
| **04 · Together & Friends** | Bloom IDs, friend requests, user discovery & **Follow graph**, privacy controls, **real-time WebSocket sync** across Twin Bloom / Two Blooms / Our Moment slots, partner live cursors, and built-in Session Chat. |
| **05 · Live Bloom** | Two-person WebRTC video rooms with shared flower/filter/layout and synchronized countdown captures. |
| **06 · Unified Bloom Chat** | 3-column responsive workspace for **Direct Messages**, **Group Chats**, and the open **Studio Lounge**, with interactive flower cards, photo sharing, and periodically refreshed messages. |

---

## 1. Requirements & Quick Start

- **Node.js 22+**, **Python 3.12+**, and a Supabase PostgreSQL project

From PowerShell at the repository root:

```powershell
py -3.12 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt -r backend\requirements-postgres.txt
Copy-Item backend\.env.local.example backend\.env.local
npm install
npm run dev
```

Before starting, edit `backend\.env.local` and set `DATABASE_URL`, `BLOOM_SECRET_KEY`, and `GOOGLE_CLIENT_ID`. Get the PostgreSQL connection URI from Supabase **Project Settings → Database → Connect**; use a session-pooler URI with SSL enabled. The local and production environment files are separate, but both can point to the same Supabase project for shared accounts and data.

Open **http://localhost:3000**. Vite serves React and proxies `/api` requests to FastAPI on port `8000`. `npm run dev` starts both services using the Python virtual environment at `backend\.venv`.

To enable Google sign-in, create a Google OAuth **Web application** client, add `http://localhost:3000` and `https://bloom-ok8t.onrender.com` as authorized JavaScript origins, then set its client ID as `GOOGLE_CLIENT_ID` in both environments. Bloom continues to support username/password login. A Google identity creates a Bloom account on first use and is not automatically linked to an existing password account.

For production, copy the values from `backend\.env.production.example` into the hosting provider's environment settings. Add `GOOGLE_CLIENT_ID` in the Render dashboard. The Render blueprint still points at its existing PostgreSQL database until the migration procedure below has passed verification. Keep real passwords and secrets out of source control. Using one database locally and in production means local writes affect live data; use a separate Supabase project if you need isolation.

### Scripts

| Command | Purpose |
| --- | --- |
| `npm run dev` | Runs FastAPI on port `8000` and Vite on port `3000` |
| `npm run dev:node` | Runs the legacy Node/Express development server |
| `npm run lint` | Type-checks the legacy Node server and React frontend |
| `npm test` | Runs the legacy Node test suite |
| `python -m unittest discover -s tests -v` (from `backend`) | Runs FastAPI tests against a temporary SQLite database |
| `npm run build` | Type-checks and builds `frontend/dist` for production |
| `npm start` | Starts the production FastAPI server (serves `frontend/dist` when built) |

---

## 2. Project Architecture

```
bloom/
├── backend/
│   ├── app/main.py             FastAPI app and API routes
│   ├── app/models.py           SQLAlchemy models (SQLite for tests; Supabase Postgres for app environments)
│   ├── app/routers/            Auth, chats, friends, journal, projects, media, live
│   └── migrations/             Alembic database migrations
├── backend/.env.local          Local config (not committed)
├── backend/.env.production     Production config (normally set in the host dashboard)
├── dev.mjs                     Starts FastAPI and Vite for local development
├── frontend/                   React + TypeScript + Vite SPA
│   └── src/
│       ├── flower/             Turtle engine, petal curves, SVG/PNG renderer, `.bloom.json` recipes
│       ├── imaging/            Non-destructive crop, multi-flower composition, strips & filters
│       ├── cam/                Camera access & MediaPipe hand tracking
│       ├── lib/                API client, `BloomWsClient`, session provider, IndexedDB/server stores
│       ├── components/         Stage, controls, reactions bar, share modal, inbox/notifications
│       └── pages/              Studio, Cam, Journal, Scrapbook, Friends, Together, Live, Chat, Account
├── server.ts and server/       Legacy Node backend, available through `npm run dev:node`
└── legacy/                     Original Python Turtle implementation & static prototype
```

---

## 3. Privacy & Security Model

- **Authentication**: Bloom passwords use Python `scrypt`; Google ID tokens are verified against the configured OAuth client ID. Sessions use `httpOnly` signed cookies.
- **Database**: SQLAlchemy connects to Supabase PostgreSQL using `DATABASE_URL`; the app does not need a Supabase service-role key.
- **CSRF & Origin Protection**: All mutating API requests require `X-Bloom-Client: 1`; WebSocket handshakes enforce `Origin` validation.
- **Granular Privacy**: Users configure `profile_visibility` (`everyone` / `friends` / `private`), `allow_dm_from` (`everyone` / `friends`), `discoverable`, and `show_online`.
- **Private Media Access Control**: Media blobs are verified on every request (`canViewMedia`), allowing owners, active project co-members, active live room participants, and authorized chat participants only.

## 4. Safe Render PostgreSQL → Supabase Migration

**Render remains the active production database. No migration or production `DATABASE_URL` change has been approved or performed.** Keep it active until the user explicitly approves cutover and every pre-cutover verification passes.

The migration utility never modifies the Render source, refuses to restore over colliding target tables, restores in a single transaction, and stores a SHA-256 checksum plus per-table row counts, data hashes, and schema metadata in a sidecar manifest. Verification compares source and target row counts and data hashes (excluding only Alembic's version marker, which changes during the target migration), confirms source columns and their types, nullability (allowing only the intentional `users.password_hash` nullable change from revision `0003`), primary/unique/check/foreign-key constraints and indexes, and requires migrated foreign keys to be validated. The scripts do not print or store connection URIs. The rollback smoke test writes records in a transaction and checks that they are removed by rollback.

### Disposable rehearsal (before any production migration)

Use an isolated, disposable PostgreSQL server and two empty databases. Never use Render, Supabase production, or production credentials for this rehearsal. The rehearsal runner prompts (with hidden input) for `BLOOM_TEST_POSTGRES_ADMIN_URL`; it refuses non-loopback hosts, creates only uniquely named `bloom_mig_test_*` databases, and removes only those databases after the run. The API smoke test likewise permits local use only for one of those generated database names.

Install a local PostgreSQL server and compatible client tools (`pg_dump`, `pg_restore`). From PowerShell in `backend\`, run:

```powershell
python scripts\test_migration_workflow.py
```

The rehearsal seeds linked source records, creates a backup, restores it, verifies the migrated schema, record counts, row hashes, and relationships, runs Alembic against the disposable target only, intentionally mutates a test row to prove the data-hash check detects changes, and exercises the API with rollback-only test data. This runner rejects non-loopback hosts and creates only generated disposable database names.

### Production preflight

After a successful rehearsal, install matching PostgreSQL client tools on the migration machine. Supply `RENDER_DATABASE_URL` and `SUPABASE_DATABASE_URL` in the protected shell environment (or use the scripts' hidden prompts). Do not put credentials in command arguments, source files, screenshots, or chat. Keep Render writes quiesced from backup through cutover. **Do not deploy this application revision to Render before completing the steps below:** production auto-migrations are enabled, so deploying early could alter the Render source schema.

From PowerShell in `backend\`:

```powershell
python scripts\migrate_render_to_supabase.py backup --dump backups\render-before-supabase.dump --confirm-quiesced
python scripts\migrate_render_to_supabase.py restore --dump backups\render-before-supabase.dump
python scripts\migrate_render_to_supabase.py migrate
python scripts\migrate_render_to_supabase.py verify --dump backups\render-before-supabase.dump
python scripts\verify_supabase_operations.py --confirm-rollback-test
```

The target must be a fresh Supabase database without table-name collisions. `restore` does not use `--clean` or drop operations. The Alembic command targets Supabase only. Confirm all commands exit successfully and retain the backup and manifest securely. Then stop and obtain explicit user approval before changing production.

### Approved cutover

1. Confirm a fresh, checksummed backup exists, the Render app is quiesced, and the production preflight above passed. Keep the Render database resource and original connection setting available for rollback.
2. With explicit approval, set the Render service's `DATABASE_URL` in the Render dashboard to the verified Supabase URI. Change `render.yaml` from the Render `fromDatabase` reference to `sync: false`; **keep the `databases: bloom-db` resource declared**.
3. Deploy the application revision that includes the new schema and API code. Check deployment logs and `/api/health`, then verify sign-in, friend messaging, group chat, message read state, and core data reads/writes. Keep writes limited until these checks pass.
4. Monitor errors and database activity. Keep both databases and the secure backup; do not delete the Render database as part of cutover.

### Rollback

If cutover validation fails, stop new writes first. In the Render dashboard, set `DATABASE_URL` back to the saved Render PostgreSQL URI (or restore its `fromDatabase` reference), redeploy the last known-good application revision, and verify `/api/health`, sign-in, and database-backed features against Render. Keep Supabase and all backups intact while diagnosing.

Rollback to Render does **not** copy writes made after cutover back from Supabase. If production writes were accepted after the switch, preserve both databases and reconcile those records before reopening writes; do not blindly overwrite either database. Keep the Render database until the new production database is stable and a separate retirement decision is explicitly approved.
