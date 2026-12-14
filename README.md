# Bloom 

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

- **Node.js 22+**, **Python 3.12+**, and a [Neon](https://neon.com) Postgres project

From PowerShell at the repository root:

```powershell
py -3.12 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt -r backend\requirements-postgres.txt
Copy-Item backend\.env.local.example backend\.env.local
npm install
neon link --project-id <your-neon-project-id> --branch production
neon deploy
npm run dev
```

The [Neon CLI](https://neon.com/docs/cli/install) (`npm i -g neon`, then `neon login` once) links this folder to your Neon project and writes the connection settings for you. `neon link` records the project in `.neon` and pulls `DATABASE_URL` into the repository-root `.env.local`. `neon deploy` applies `neon.ts`, which turns on Neon Auth, and adds `NEON_AUTH_BASE_URL` and `NEON_AUTH_JWKS_URL` to the same file. In development the backend reads that file after `backend\.env.local`, so switching branches with `neon checkout <branch>` just works. Both files are git-ignored. Leave `BLOOM_SECRET_KEY` empty in development; Bloom generates one. Bloom creates its tables on first start (`BLOOM_AUTO_MIGRATE=true`).

Open **http://localhost:3000**. Vite serves React and proxies `/api` requests to FastAPI on port `8000`. `npm run dev` starts both services using the Python virtual environment at `backend\.venv`.

**Sign-in.** New accounts sign up with email and password through [Neon Auth](https://neon.com/docs/auth/overview) (managed Better Auth). The browser uses the `@neon/auth` SDK, then sends the backend a short-lived Neon Auth JWT. The backend verifies it against the branch's JWKS (EdDSA) and issuer, links it to a Bloom account (`users.neon_auth_id`), and starts the usual Bloom session cookie. Bloom username/password accounts keep working. Email verification is off by default: `neon neon-auth config email-password get` shows the setting. Localhost is trusted by default; add each production origin with `neon neon-auth domain add https://your-host`. Google sign-in is optional and appears only when `GOOGLE_CLIENT_ID` is set.

For production, copy the values from `backend\.env.production.example` into the hosting provider's environment settings. On Render, set `DATABASE_URL` (the Neon pooled URI) and `NEON_AUTH_BASE_URL` (`neon neon-auth status` → Base URL) under the service's **Environment** tab; `render.yaml` no longer creates a Render database. Keep real passwords and secrets out of source control. Using one database locally and in production means local writes affect live data; use a separate Neon branch (`neon checkout dev --create`) if you need isolation. Each Neon branch has its own Neon Auth users.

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
│   ├── app/models.py           SQLAlchemy models (SQLite for tests; Neon Postgres for app environments)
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

- **Authentication**: Email accounts live in Neon Auth; their JWTs are verified (EdDSA signature, issuer, expiry) against the branch's JWKS before a Bloom session is issued. Bloom username passwords use Python `scrypt`; optional Google ID tokens are verified against the configured OAuth client ID. Sessions use `httpOnly` signed cookies.
- **Database**: SQLAlchemy connects to Neon Postgres using `DATABASE_URL` over TLS (`sslmode=require`); no other Neon credentials are needed.
- **CSRF & Origin Protection**: All mutating API requests require `X-Bloom-Client: 1`; WebSocket handshakes enforce `Origin` validation.
- **Granular Privacy**: Users configure `profile_visibility` (`everyone` / `friends` / `private`), `allow_dm_from` (`everyone` / `friends`), `discoverable`, and `show_online`.
- **Private Media Access Control**: Media blobs are verified on every request (`canViewMedia`), allowing owners, active project co-members, active live room participants, and authorized chat participants only.

## 4. Moving Existing Data from Render to Neon (optional)

`render.yaml` no longer declares a Render database. Removing it from the Blueprint does **not** delete it: the database stays in the Render dashboard until you delete it there. Delete it only once you are sure you no longer need its data, or after copying the data into Neon with the steps below. On Render's free plan the database expires on its own after its trial period, so copy anything you want to keep first.

The migration utility never modifies the Render source, refuses to restore over colliding target tables, restores in a single transaction, and stores a SHA-256 checksum plus per-table row counts, data hashes, and schema metadata in a sidecar manifest. Verification compares source and target row counts and data hashes (excluding only Alembic's version marker, which changes during the target migration), confirms source columns and their types, nullability (allowing only the intentional `users.password_hash` nullable change from revision `0003`), primary/unique/check/foreign-key constraints and indexes, and requires migrated foreign keys to be validated. The scripts do not print or store connection URIs. The rollback smoke test writes records in a transaction and checks that they are removed by rollback.

### Disposable rehearsal (recommended first)

Use an isolated, disposable PostgreSQL server and two empty databases. Never use Render, Neon production, or production credentials for this rehearsal. The rehearsal runner prompts (with hidden input) for `BLOOM_TEST_POSTGRES_ADMIN_URL`; it refuses non-loopback hosts, creates only uniquely named `bloom_mig_test_*` databases, and removes only those databases after the run. The API smoke test likewise permits local use only for one of those generated database names.

Install a local PostgreSQL server and compatible client tools (`pg_dump`, `pg_restore`). From PowerShell in `backend\`, run:

```powershell
python scripts\test_migration_workflow.py
```

### Copy Render data into Neon

1. Install PostgreSQL 18 client tools (`pg_dump`, `pg_restore`); they must be at least as new as both servers.
2. The target must be an **empty** Neon database. Bloom creates its tables the first time it connects, so if the app has already run against your Neon database, create a fresh one for the import (Neon console → **Databases → New database**) and use that.
3. Supply `RENDER_DATABASE_URL` (Render dashboard → the database → **External Database URL**) and `NEON_DATABASE_URL` in the shell environment, or let the scripts prompt for them with hidden input. `NEON_DATABASE_URL` must be Neon's **direct** connection string: in the Connect dialog, turn **Connection pooling off** (the host must not contain `-pooler`). Do not put credentials in command arguments, source files, screenshots, or chat.
4. Keep writes to the old Render app stopped from backup through cutover.

From PowerShell in `backend\`:

```powershell
python scripts\migrate_render_to_neon.py backup --dump backups\render-before-neon.dump --confirm-quiesced
python scripts\migrate_render_to_neon.py restore --dump backups\render-before-neon.dump
python scripts\migrate_render_to_neon.py migrate
python scripts\migrate_render_to_neon.py verify --dump backups\render-before-neon.dump
python scripts\verify_neon_operations.py --confirm-rollback-test
```

`restore` does not use `--clean` or drop operations, and `migrate` runs Alembic against Neon only. Confirm every command exits successfully and keep the backup and its manifest somewhere safe.

### Cutover

1. In the Render dashboard, set the service's `DATABASE_URL` to the **pooled** Neon URI for the database you restored into.
2. Deploy, then check the deploy logs and `/api/health`, and verify sign-in (password and Google), friend messaging, group chat, and core reads/writes.
3. Keep the Render database and the backup until Neon has run stably. Deleting the Render database is a separate, permanent step you take in the Render dashboard.

### Rollback

If cutover validation fails, stop new writes first, set `DATABASE_URL` back to the Render database's URL (while it still exists), redeploy the last known-good revision, and verify `/api/health` and sign-in. Rolling back does **not** copy writes made on Neon back to Render; if production writes were accepted after the switch, keep both databases and reconcile those records before reopening writes.
