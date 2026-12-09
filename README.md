# PILAH Backend

PILAH is a Django REST Framework backend for a digital bank sampah management system. It implements the mobile pengelola API, SuperAdmin approval workflow, onboarding, team invitations, transaction recording, saldo updates, WhatsApp notification hooks, report export, and OpenAPI documentation.

## Stack

- Python 3.12
- Django 6
- Django REST Framework
- Simple JWT
- PostgreSQL for Docker/local production-like setup
- SQLite for direct local development by default
- drf-spectacular for OpenAPI schema
- Gunicorn and WhiteNoise for container deployment

## Main Features

- Google OAuth token verification with JWT session issuance
- Development auth token support for local testing
- Login roles for `pengelola`, `nasabah`, and `superadmin`
- Role-based API access remains scoped to `pengelola` and `superadmin`
- Bank sampah registration with pending, active, and rejected states
- SuperAdmin approval and rejection workflow
- Pengelola utama invitation links for additional team members
- Nasabah CRUD with manual per-bank codes
- Jenis sampah CRUD with material categories
- Atomic transaction creation with price snapshots and saldo updates
- WhatsApp notification endpoint with configurable gateway integration
- Current saldo endpoint
- Dashboard statistics and recent transactions
- Excel export for transaction reports
- Multipart upload for bank sampah activity proof image
- Browser-based API end-to-end test runner

## Quick Start With Docker

Build and run the API with Postgres:

```bash
docker compose up --build
```

Open:

- API base: `http://localhost:8000/api/v1/`
- API test runner: `http://localhost:8000/api-test/`
- OpenAPI schema: `http://localhost:8000/api/schema/`
- Swagger UI: `http://localhost:8000/api/docs/`

The API test runner, OpenAPI schema and Swagger UI are developer tools served
only when `DJANGO_DEBUG=true` (the Docker setup sets it). With `DJANGO_DEBUG=false`,
as on staging and production, they answer 404.

Create or update a SuperAdmin account:

```bash
docker compose exec web python manage.py createsuperadmin \
  --email admin@example.com \
  --password password123 \
  --nama "Admin PILAH"
```

Run tests:

```bash
docker compose exec web python manage.py test
```

Reset local Docker data:

```bash
docker compose down -v
```

For deployment, see [Google Cloud Run](CLOUD_RUN.md) or [Fly.io staging](FLY_STAGING.md).

## Direct Local Setup

Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Create a local `.env` from the example if needed:

```bash
cp .env.example .env
```

For local fake-token login, explicitly opt in after copying the example:

```env
DJANGO_DEBUG=true
PILAH_ALLOW_FAKE_GOOGLE_TOKEN=true
```

The backend refuses to start if fake tokens are enabled while debug mode is
off. Keep both values `false` for staging and production.

Run migrations:

```bash
python manage.py migrate
python manage.py seed_testing_data
```

`seed_testing_data` is idempotent and only runs locally when `DJANGO_DEBUG=true`.
It creates the deterministic banks, users, customers, waste types, balances,
transactions, and approval log used by mobile E2E tests. Re-running it updates
that fixture without deleting unrelated rows.

Start the development server:

```bash
python manage.py runserver 0.0.0.0:8000
```

Run tests:

```bash
python manage.py test
```

## Environment Variables

Common variables:

```env
DJANGO_SECRET_KEY=change-me
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
CORS_ALLOW_ALL_ORIGINS=false
CORS_ALLOWED_ORIGINS=http://localhost:7357
```

Database variables:

```env
DB_ENGINE=django.db.backends.postgresql
DB_NAME=pilah
DB_USER=pilah
DB_PASSWORD=pilah
DB_HOST=db
DB_PORT=5432
DB_CONN_MAX_AGE=60
GUNICORN_THREADS=4
```

Database connections are reused for up to 60 seconds, with a health check before
reuse. Set `DB_CONN_MAX_AGE=0` to restore a new connection for each request.
Gunicorn defaults to four threads per worker so requests can make progress while
others wait for database I/O. Set `GUNICORN_THREADS=1` to restore synchronous
workers; native `WEB_CONCURRENCY` and `GUNICORN_CMD_ARGS` overrides still apply.
Fly staging opts into four threads and 60-second reuse. Both Cloud Run production
deploy paths explicitly keep one thread and `DB_CONN_MAX_AGE=0` until the
production database connection budget is sized. Budget up to workers × threads ×
maximum instances database connections, plus connections for jobs and administration.

The [PIL-448 investigation](https://linear.app/pilah-2/document/pil-448-burst-latency-investigation-a6d1f9ee57df)
records the controlled comparisons and rollout checks.

Auth and app variables:

```env
GOOGLE_CLIENT_ID=
PILAH_ALLOW_FAKE_GOOGLE_TOKEN=false
# Default for CSRF_TRUSTED_ORIGINS only; not used to build invite links.
PILAH_PUBLIC_APP_URL=https://pilah.example.com
# Required invite/legacy-redirect origin; no production fallback is used.
PILAH_WEB_ORIGIN=https://web.example.com
PILAH_SUPERADMIN_EMAILS=admin@example.com,another-admin@example.com
PILAH_REVIEW_SUPERADMIN_EMAILS=pilah.superadmin@pilah.com
PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS=pilah.pengelola@pilah.com,pilah.pengurus@pilah.com,pilah.nasabah@pilah.com,pilah.superadmin@pilah.com
```

Local Docker Compose defaults `PILAH_WEB_ORIGIN` to `http://localhost:7357`.
Set it in your Compose environment if Flutter web runs at a different origin.

`CORS_ALLOWED_ORIGINS` is a comma-separated list of browser origins (scheme,
host, and optional port; no path). For web Google login, set backend
`GOOGLE_CLIENT_ID` to the same Web OAuth client ID used by mobile's
`GOOGLE_SERVER_CLIENT_ID`; the API validates the token audience against it.

Set `PILAH_SUPERADMIN_EMAILS` on Fly and as a GitHub repository variable for
Cloud Run. It is the authoritative comma-separated list of Superadmin Google
accounts. The deploy workflow stops before deployment if the repository
variable is empty. Set `PILAH_REVIEW_SUPERADMIN_EMAILS` and
`PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS` as separate GitHub repository
variables. The first grants app-only Superadmin access; the second lists the
password review accounts whose login does not require Google email verification.
It does not grant Superadmin access.

`PILAH_REVIEW_SUPERADMIN_EMAILS` grants app-only Superadmin access to the
synthetic review approval flow. These users never receive Django staff or
superuser access, and their bank approval API is limited to the synthetic
pending review bank. Keep this list separate from `PILAH_SUPERADMIN_EMAILS`;
startup fails if the normalized email lists overlap.

WhatsApp gateway variables:

```env
WHATSAPP_GATEWAY_URL=
WHATSAPP_GATEWAY_TOKEN=
WHATSAPP_GATEWAY_TIMEOUT=10
TWILIO_ACCOUNT_SID=
TWILIO_AUTH_TOKEN=
TWILIO_API_KEY_SID=
TWILIO_API_KEY_SECRET=
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
TWILIO_MESSAGING_SERVICE_SID=
TWILIO_CONTENT_SID=
```

## Development Auth Tokens

When `PILAH_ALLOW_FAKE_GOOGLE_TOKEN=true`, local development can use fake Google tokens.

Pengelola:

```json
{
  "id_token": "dev-pengelola:user@example.com:User Name"
}
```

SuperAdmin:

```json
{
  "id_token": "dev-superadmin:admin@example.com:Admin Name"
}
```

The `/api-test/` Run Full Flow runner uses the first address in
`PILAH_SUPERADMIN_EMAILS` as its stable SuperAdmin identity. For local fake-auth
runs, use an address that is allowlisted and belongs to a SuperAdmin test account.

Nasabah:

```json
{
  "id_token": "dev-nasabah:nasabah@example.com:Nasabah PILAH"
}
```

Role-specific token prefixes are local test helpers and work only while
`PILAH_ALLOW_FAKE_GOOGLE_TOKEN=true`. A new identity using `dev:email:name`
still goes through role selection; an existing account signs in with its stored
role. Google profile claims cannot assign a PILAH role.

Use only real Google ID tokens in production.

## Staging E2E data and Google accounts

Staging keeps genuine Google OAuth enabled. Add the staging test-account
emails to the Google OAuth consent screen's test-user list, and configure the
same values as GitHub `staging` environment variables:

```text
PILAH_SEED_PENGURUS_EMAIL
PILAH_SEED_CUSTOMER_EMAIL
PILAH_SEED_CUSTOMER_TWO_EMAIL
PILAH_SEED_SUPERADMIN_EMAIL
PILAH_SEED_PENDING_PENGURUS_EMAIL
PILAH_SEED_INDUK_EMAIL
```

`PILAH_SEED_INDUK_EMAIL` is optional and defaults to
`induk.demo@example.com` in both the workflow and seed command.

The old `PILAH_SEED_OPERATOR_EMAIL` and
`PILAH_SEED_PENDING_OPERATOR_EMAIL` names remain supported as temporary
fallbacks; the Pengurus names take precedence. The command also accepts the
old `--operator-email` and `--pending-operator-email` flags.

Set `PILAH_SUPERADMIN_EMAILS` on Fly to the comma-separated authoritative
Superadmin Google accounts; the seeded Superadmin email must be included. The
Cloud Run workflow reads the production allowlist from the GitHub variable with
the same name.
Existing Superadmin accounts not present in this list cannot use Google login.

CI automatically seeds `pilah-be-staging` only after a verified staging deploy
and successful health check. Seeding is part of deploy success, uses the same
idempotent fixture command and never resets unrelated data or enables fake
Google tokens. Non-debug seeding requires runtime `PILAH_ENVIRONMENT=staging`,
confirmation and an allowlisted fixture Superadmin; production always rejects
fixtures. See [Fly.io staging](FLY_STAGING.md) for required variables.

The staging dashboard is `https://pilah-web-staging.fly.dev`, separate from the
backend origin `https://pilah-be-staging.fly.dev`. Mobile `BASE_URL_DEV` and
`BASE_URL_PROD` use backend origins without paths because request paths already
include `/api/v1`. Set the backend repository variable `PILAH_WEB_ORIGIN` to the
canonical dashboard HTTPS origin before production deployment. Set
`PILAH_WEB_ALLOWED_ORIGINS` to a comma-separated list of exact HTTPS origins to
allow multiple dashboard hosts for CORS and CSRF. Include the canonical origin.
If the list is unset, deployment allows only the canonical origin. Add each
dashboard origin to the Google Web OAuth client's Authorized JavaScript
origins. Backend `GOOGLE_CLIENT_ID` must match frontend `GOOGLE_SERVER_CLIENT_ID`.
Both generated invite links and legacy backend `/invite/<token>` redirects use
`PILAH_WEB_ORIGIN`. It is required: without it, invite GET/POST and legacy
redirects return 503, and a failed POST does not create or rotate a token.
`PILAH_PUBLIC_APP_URL` only supplies the default for `CSRF_TRUSTED_ORIGINS`
when that setting is unset; it is not an invite-link or API base. New web-origin
links intentionally open in the browser on Android; previously shared links to
the backend host retain the native app-link behavior. Older `/invite?token=...` links
remain supported by the native app; browser fallback does not forward those
query tokens. See [Cloud Run](CLOUD_RUN.md) for first-deploy URL ordering and
IAM, and [Fly staging](FLY_STAGING.md) for its configured origin.

Production deployment on `main` automatically runs `bootstrap_superadmins` and
the production demo seed in Cloud Run Jobs with the service's image, DB
environment and runtime identity. The seed runs a dry-run first and applies
only if that succeeds. It creates only missing global allowlisted Superadmins
(Google login, no usable password); existing profiles/passwords remain
unchanged. Role conflicts and missing/invalid allowlists fail deployment.
Manual Cloud Run deployment uses the same bootstrap and seed. Neither cloud
provisioning nor OAuth Console configuration is performed by this code delivery
itself.

## Production password review accounts

The `seed_play_demo_accounts` command provisions PILAH roles for these existing
password-login identities:

- Pengelola: `pilah.pengelola@pilah.com`
- Pengurus: `pilah.pengurus@pilah.com`
- Nasabah: `pilah.nasabah@pilah.com`
- Review Superadmin: `pilah.superadmin@pilah.com`

These addresses are login identifiers; the seed does not create mailboxes or
support signup, email delivery, or password reset. The four accounts use the
same password from the Secret Manager secret `PILAH_REVIEW_ACCOUNT_PASSWORD`.
Cloud Run receives it through a Secret Manager reference, and the seed stores
only Django password hashes. Do not put the password in source control, GitHub
variables, or deployment command arguments. Use your organization's secure
credential-sharing process when providing review access.

Before deployment, set the GitHub repository variable
`PILAH_REVIEW_SUPERADMIN_EMAILS` to include
`pilah.superadmin@pilah.com`, and remove it from `PILAH_SUPERADMIN_EMAILS`.
Set `PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS` to all four addresses above.
The review Superadmin must not overlap the global Superadmin list. The Cloud
Run runtime service account needs `roles/secretmanager.secretAccessor` on the
password secret. The production workflow validates the lists, deploys the
service with the secret reference, then runs the seed's dry-run and apply steps
using the deployed image and production database. The container entrypoint
applies database migrations before the post-deploy seed job runs.

The commands can also be used by an authorized production operator. The Secret
Manager reference and its runtime service account access must be configured;
the dry-run requires the secret to be available too:

```bash
python manage.py seed_play_demo_accounts --dry-run
python manage.py seed_play_demo_accounts --confirm-production
```

The command fails outside production, when Django debug mode is enabled, when
the review Superadmin email is not in the review-only list, any review email is
missing from the verification exemption list, the shared password is absent, or
a seeded identity conflicts with existing data. An unambiguous identity owned
by the previous seed is migrated in place: its user ID, role, bank relationship,
membership, and synthetic history are preserved while the email and password
are updated and the old Google subject binding is cleared. Unrelated or
ambiguous rows make the command stop before writing.

The seed creates one active synthetic bank with a primary Pengelola, a
non-primary Pengurus, and one approved Nasabah; four active waste types; three
historical setoran; two published schedules; and a separate synthetic pending
bank owned by a non-login `.example.test` account. The fresh Nasabah balance is
derived from the transaction ledger and is Rp21.250, with no payout history or
extra Nasabah roster. The review Superadmin remains app-only and synthetic-only,
without Django staff or superuser access.

The command uses stable IDs and only changes its seeded rows. Re-running it
preserves unrelated tenant data and any approval decision on the synthetic
review bank. It refreshes the two schedule dates to 7 and 14 days from the run
date, updates the seeded catalog and transaction snapshots, and recalculates
saldo from all setoran and pencairan ledger rows. It runs only as a
post-deployment Cloud Run Job, never during application startup; do not point a
local database client at production to run it.

Bank Sampah organizations can be `mandiri`, `induk`, or `unit`. A unit must
belong to an induk organization. A Nasabah user can have one membership per
bank and can belong to multiple banks.

## Role Flow

Pengelola utama flow:

1. Login with Google.
2. Complete profile through `PUT /api/v1/onboarding/profile`.
3. Register bank sampah through `POST /api/v1/onboarding/bank-sampah`.
4. Bank status becomes `pending`.
5. Pengelola is blocked from operational APIs until approval.
6. SuperAdmin approves through `POST /api/v1/superadmin/bank-sampah/:id/approve`.
7. Bank status becomes `active`.
8. Pengelola can access dashboard, CRUD, transactions, reports, settings, and team management.

Invited pengelola flow:

1. Pengelola utama creates an invite through `POST /api/v1/team/invite`.
2. The app previews the bank name before sign-in through `POST /api/v1/invites/preview`.
3. If the visitor accepts in the app, they continue with their current account
   or register/sign in with Google. Declining does not revoke the link.
4. The app redeems the invite through authenticated `POST /api/v1/invites/accept`.
5. The invited user can use operational APIs after joining the active bank and
   completing their profile. Only a primary pengelola can generate invite links.

Multiple Pengurus Utama:

- A Pengurus Utama can promote another active, profile-complete Pengurus or
  demote another active lead in the same bank with `POST /api/v1/team/promote`
  or `POST /api/v1/team/demote`, each with `{"id": "<user-uuid>"}`. A lead
  with an incomplete profile can still be demoted. The response contains the
  updated `members` list. Self-demotion is not supported.
- A Pengurus Utama can remove another lead using `DELETE /api/v1/team/<user-uuid>`.
  Team changes lock the bank and recheck the caller, preserving at least one
  eligible lead. The legacy `POST /api/v1/team/transfer` still transfers the
  caller's position. Lead changes are recorded in `pengurus_utama_change_log`.
  Promotion, demotion, and removal notify the affected member. Demotion,
  handover, and removal revoke the bank's current invite link.
- SuperAdmin bank responses include every active lead in `pengelola_utama_list`;
  the existing `pengelola_utama` field remains available for older clients.
- Django admin cannot change a lead's bank or lead flag, deactivate an active
  lead, or delete a lead. It may reactivate a lead or mark an incomplete lead's
  profile complete to restore access. If a bank has no eligible lead, recovery
  is not yet exposed in the application; contact an administrator for a
  controlled, audited data repair.
- Migration `0047` removes the former one-lead constraint. Rolling it back
  requires first resolving banks with multiple leads; do not silently remove
  lead privileges during rollback.

SuperAdmin flow:

1. Login as SuperAdmin or provision an account with the management command.
2. List registration requests with `GET /api/v1/superadmin/bank-sampah?status=pending`.
3. Approve or reject bank sampah registrations.
4. SuperAdmin cannot use pengelola operational APIs.

## API Groups

Authentication:

- `POST /api/v1/auth/google`
- `POST /api/v1/auth/google/register`
- `POST /api/v1/auth/refresh`
- `POST /api/v1/auth/logout`
- `GET /api/v1/auth/me`

Onboarding and invites:

- `PUT /api/v1/onboarding/profile`
- `POST /api/v1/onboarding/bank-sampah`
- `POST /api/v1/invites/preview` — no authentication; send `{"token":"..."}`.
  Returns only `{"bank_sampah_nama":"..."}`, without caching or writing data.
  Missing or unusable tokens return 400 with an Indonesian error message.
- `POST /api/v1/invites/accept`

Bank sampah and team:

- `GET /api/v1/bank-sampah/me`
- `PUT /api/v1/bank-sampah/me`
- `GET /api/v1/team`
- `POST /api/v1/team/invite`

Nasabah:

- `GET /api/v1/nasabah`
- `POST /api/v1/nasabah`
- `GET /api/v1/nasabah/:id`
- `PUT /api/v1/nasabah/:id`
- `PATCH /api/v1/nasabah/:id/status`
- `GET /api/v1/nasabah/:id/saldo`

Daftar nasabah menerima `urutan=nomor|nama|terbaru|saldo_terbesar|saldo_terkecil`.
Bawaan (termasuk nilai kosong atau tidak dikenal) adalah `nomor` menaik. `nama`
mengurutkan A–Z tanpa membedakan huruf besar/kecil; `terbaru` memakai
`tanggal_daftar` menurun; saldo diurutkan sesuai pilihan, dengan saldo yang
belum ada dianggap nol. Semua pilihan memakai `nomor` menaik sebagai pemutus
seri. Pertahankan `urutan`, `search`, dan `status` saat berpindah halaman
(`page` / `page_size`) agar urutan stabil selama datanya tidak berubah.

`search` (minimal 2 karakter) mencocokkan sebagian atau seluruh nama, ID nasabah
(`nomor`, tampil sebagai `kode`), nomor HP, atau email, tanpa membedakan huruf
besar/kecil, dan hanya di bank sampah pemanggil.

Jenis sampah:

- `GET /api/v1/jenis-sampah`
- `POST /api/v1/jenis-sampah`
- `PUT /api/v1/jenis-sampah/:id`
- `PATCH /api/v1/jenis-sampah/:id/status`
- `POST /api/v1/jenis-sampah/:id/harga` — `{harga_per_kg, berlaku_mulai?}`;
  tanpa `berlaku_mulai` harga berlaku sekarang. Respons jenis sampah memuat
  `harga_per_kg` yang berlaku, `harga_berlaku_mulai`, dan `harga_terjadwal`
  (`{harga_per_kg, berlaku_mulai}` atau `null`).
- `GET /api/v1/jenis-sampah/:id/harga` — riwayat versi harga, terbaru dulu,
  dengan pagination standar. Setiap baris: `id`, `harga_per_kg`, `satuan`,
  `berlaku_mulai`, `dibuat_oleh` (nama, `null` untuk data hasil migrasi), dan
  `status`: `terjadwal`, `berlaku`, `sebelumnya`, atau `digantikan` (harga
  terjadwal yang sudah dikoreksi versi lain dengan `berlaku_mulai` sama).

Transaksi:

- `GET /api/v1/transaksi`
- `POST /api/v1/transaksi`
- `GET /api/v1/transaksi/:id`
- `POST /api/v1/transaksi/:id/notify-wa`
- `GET /api/v1/transaksi/export`

Pencairan:

- `GET /api/v1/pencairan`
- `GET /api/v1/pencairan?nasabah_id=:id&periode=:periode&search=:nama`
- `GET /api/v1/pencairan/:id`
- `PATCH /api/v1/pencairan/:id`
- `GET /api/v1/pencairan/:id/riwayat`

Draft pencairan (pengurus only):

- `GET /api/v1/draft-pencairan`
- `POST /api/v1/draft-pencairan`
- `GET /api/v1/draft-pencairan/:id`
- `PATCH /api/v1/draft-pencairan/:id`
- `POST /api/v1/draft-pencairan/:id/batalkan`
- `POST /api/v1/draft-pencairan/:id/konfirmasi`
- `GET /api/v1/draft-pencairan/:id/export?berkas=pdf|xlsx`
- `GET /api/v1/draft-pencairan/kandidat`
- `POST /api/v1/draft-pencairan/batch`

Dashboard and settings:

- `GET /api/v1/dashboard/stats`
- `GET /api/v1/dashboard/recent-transactions`
- `GET /api/v1/pengaturan/wa-template`
- `PUT /api/v1/pengaturan/wa-template`

SuperAdmin:

- `GET /api/v1/superadmin/bank-sampah`
- `GET /api/v1/superadmin/bank-sampah/:id`
- `POST /api/v1/superadmin/bank-sampah/:id/approve`
- `POST /api/v1/superadmin/bank-sampah/:id/reject`

## Pencairan

Pencairan rows are created only by confirming a draft (see [Draft
pencairan](#draft-pencairan)); there is no endpoint that records a payout for a
single nasabah, so `POST /api/v1/pencairan` returns 405.

A pencairan carries `status` (`tercatat`) plus the `saldo_sebelum` and
`saldo_sesudah` snapshots taken when the payout was recorded. `saldo_sesudah`
is rounded down to whole rupiah, and saldo history (`saldo_setelah_transaksi`,
export) debits `saldo_sebelum - saldo_sesudah`, so it matches the stored saldo.

Only pengurus edit pencairan. `GET /api/v1/pencairan` and
`GET /api/v1/pencairan/:id` also accept nasabah accounts, which see only the
pencairan on their own memberships. Django admin shows pencairan read-only.

## Draft pencairan

A pengurus plans a payout for one or many nasabah as a **draft**, checks the
numbers, pays outside the app (transfer or cash), then **confirms** the payment.
A draft never changes a saldo: only confirmation does, once, atomically.

Status is `draft`, `dikonfirmasi` or `dibatalkan`. A confirmed or cancelled
draft is final: changing or cancelling it returns 409, and so does confirming
it twice.

```http
POST /api/v1/draft-pencairan
{
  "nama": "Cair Oktober",
  "potongan_jenis": "persen",
  "potongan_nilai": "10",
  "items": [
    { "nasabah_id": "uuid", "nominal": "100000", "metode": "transfer" },
    { "nasabah_id": "uuid", "potongan_jenis": "rupiah", "potongan_nilai": "1500" }
  ]
}
```

| Field | Rule |
| --- | --- |
| `nama` | Optional, max 150 characters. Blank becomes `Pencairan 7 Okt 2026, 14:35` (the current date and time in WIB). |
| `potongan_jenis`, `potongan_nilai` | The draft's default potongan: `persen` (0-100) or `rupiah`. Sent together. |
| `jumlah_jenis`, `jumlah_nilai` | The jumlah last applied to everyone (`persen` 0-100, or whole `rupiah`), kept so the form reopens as it was. Sent together; only a record, the item nominals decide what is paid. `null` for both clears it. |
| `items[].nasabah_id` | Required. Active, approved nasabah of the pengurus' bank; once per draft. |
| `items[].nominal` | Optional, defaults to the whole saldo. Whole rupiah, above zero, not above the saldo. |
| `items[].metode` | `tunai` (default) or `transfer`. |
| `items[].potongan_jenis`, `items[].potongan_nilai` | The item's own potongan, overriding the draft default. `null` for both clears it. |

A potongan is rounded **down** to whole rupiah per item, and the draft totals
are sums of the items. A potongan above its item's nominal is rejected. Each
item reports `potongan` (the effective amount), `dibayar` (`nominal - potongan`)
and `saldo_saat_ini`.

`PATCH` takes the same body, every field optional. `items`, when sent, is the
whole desired list: a field left out of an item keeps its value, and an item
left out of the list is removed.

A draft holds at most **1000 nasabah**, on create, `PATCH` and `batch` alike;
past that the request is rejected with 422 and the pengurus splits the payout
into several drafts. A draft is read, saved and confirmed whole, in one request
and one transaction, which is what the limit protects. Items always come back
ordered by nasabah name, then id, so they can be paginated by cursor if banks
ever outgrow the limit; the totals are already computed server-side.

`POST /api/v1/draft-pencairan/:id/konfirmasi` re-checks every item against the
saldo as it is now, reports all failing items before writing anything, then
debits each nasabah and writes one `pencairan` per item (carrying `potongan` and
the draft). `nominal` still leaves the saldo in full; the potongan is only
recorded. A pencairan with a potongan cannot have its `nominal` or `tanggal`
edited afterwards.

`GET /api/v1/draft-pencairan/:id/export?berkas=pdf|xlsx` downloads the draft as
PDF or Excel. It works in any status, repeatedly, and changes nothing.

`POST /api/v1/draft-pencairan/export?berkas=pdf|xlsx` takes the same body as a
create and returns the file for that draft as it stands, without saving it: the
draft is built and validated, then rolled back. Use it to export edits that were
not saved yet.

`GET /api/v1/draft-pencairan/kandidat` lists, unpaginated, the nasabah that can
still be paid out (active, approved, saldo of at least Rp 1) so a picker can
select across pages. It accepts `search` (2+ characters), `saldo_min` and
`ordering` (`nama`, `-nama`, `saldo`, `-saldo`). With `termasuk_kosong=true` it
also lists nasabah whose saldo is Rp 0 or who have no saldo yet, so a picker can
show them as empty; they still cannot be put in a draft.

`POST /api/v1/draft-pencairan/batch` builds a draft from `{"semua": true}` or
`{"nasabah_ids": [...]}`, paying each their whole saldo with the optional
`nama`, `metode` and default potongan. Anyone who cannot be paid is skipped and
listed in `dilewati` with the reason, instead of failing the rest.

### Riwayat pencairan filters

`GET /api/v1/pencairan` accepts, in any combination:

| Parameter | Values | Notes |
| --- | --- | --- |
| `periode` | `hari_ini`, `minggu_ini`, `bulan_ini`, `bulan_lalu`, `custom` | Same values as the transaksi list. Omitted means the whole history (transaksi defaults to `hari_ini` instead). An unrecognized value is ignored rather than rejected, also as on the transaksi list, so it reads as the whole history too. |
| `dari_tanggal`, `sampai_tanggal` | `YYYY-MM-DD` | Required with `periode=custom`: missing returns 422, an end before the start returns 400. |
| `nasabah_id` | UUID | One nasabah's riwayat. |
| `search` | 2+ characters | Case-insensitive match on the nasabah name. A shorter value is ignored, so clients should not send one. |

Results are always limited to the pengurus' own bank sampah, newest first, paginated.

### Editing a pencairan

Pengurus correct a recorded payout with `PATCH /api/v1/pencairan/:id`. Every
edit keeps the replaced version as an append-only revision.

```http
PATCH /api/v1/pencairan/:id
{
  "nominal": "150000",
  "tanggal": "2026-09-19T10:15:00+07:00",
  "metode": "transfer",
  "keterangan": "Ditransfer ke BRI",
  "alasan": "Salah ketik nominal"
}
```

| Field | Rule |
| --- | --- |
| `alasan` | Required, max 255 characters. Stored with the replaced version. |
| `nominal`, `metode`, `keterangan` | Optional, same rules as recording. |
| `tanggal` | Optional. Not in the future, and at most `BATAS_MUNDUR_TANGGAL_PENCAIRAN_HARI` (7) days before the tanggal the pencairan was first recorded with, however many edits follow. |

An edit that changes nothing returns 422. Changing `nominal` or `tanggal`
recomputes `saldo_sebelum`/`saldo_sesudah` of this and every later pencairan of
the nasabah and moves the saldo by the difference, all in one transaction. The
edit is rejected (422 on `nominal`) if the saldo would not cover this or any
later pencairan. Later pencairan are not marked as edited.

Pencairan responses carry `diperbarui` (true once edited) and
`tanggal_edit_minimum`, the earliest tanggal an edit may set.

`GET /api/v1/pencairan/:id/riwayat` (pengurus only) returns the current
`pencairan` and its replaced versions in `revisi`, newest first, each with
`versi`, the old values and snapshots, `alasan`, `diubah_oleh_nama` and
`diubah_pada`. Django admin shows revisions read-only.

## Report Export

Export transaction reports:

```http
GET /api/v1/transaksi/export?periode=bulan_ini
```

Supported periods:

- `hari_ini`
- `minggu_ini`
- `bulan_ini`
- `bulan_lalu`
- `custom`, with `dari_tanggal` and `sampai_tanggal`

The export returns an `.xlsx` file with category, item, price, total weight, and Excel formulas for totals.

## WhatsApp Gateway and Twilio

The backend renders the configured WhatsApp template and sends it through Twilio when `TWILIO_ACCOUNT_SID` and either `TWILIO_AUTH_TOKEN` or `TWILIO_API_KEY_SID` plus `TWILIO_API_KEY_SECRET` are configured. Twilio WhatsApp sends require either `TWILIO_WHATSAPP_FROM` or `TWILIO_MESSAGING_SERVICE_SID`. When `TWILIO_CONTENT_SID` is set, Content Template variable `{{1}}` contains the nasabah name and `{{2}}` contains the item list without prices; otherwise the configured message is sent as a free-form `Body`.

If Twilio is not configured, the backend posts to `WHATSAPP_GATEWAY_URL` when configured.

Default outgoing JSON body:

```json
{
  "to": "+6281234567890",
  "message": "Rendered message"
}
```

If neither Twilio nor `WHATSAPP_GATEWAY_URL` is configured, the notification endpoint returns an error and updates `status_wa` to `gagal`.

## File Uploads

Bank sampah registration accepts multipart upload through `foto_kegiatan`.

Rules:

- Required
- Allowed extensions: `.jpg`, `.jpeg`, `.png`
- Maximum size: 5 MB

Local uploads are stored under `media/`. Docker persists uploads in the `media_data` volume.

## API Test Runner

Open:

```text
http://localhost:8000/api-test/
```

The runner executes the full API flow:

- Pengelola login
- Profile completion
- Bank registration
- Pending access block
- SuperAdmin approval
- Invite generation and acceptance
- Team checks
- CRUD flows
- Transaction and saldo update
- Report export
- WhatsApp notification
- Deactivation rules
- Logout

It produces a step-by-step report and can download the report as JSON.

## OpenAPI

Generate schema locally:

```bash
python manage.py spectacular --file openapi.yaml --validate
```

Served endpoints (only when `DJANGO_DEBUG=true`; 404 otherwise):

- `GET /api/schema/`
- `GET /api/docs/`

## Project Structure

```text
api/
  models.py          Domain models
  serializers.py     Validation and response shapes
  services.py        Business logic and integrations
  permissions.py     Role and bank-status gates
  views.py           API views and viewsets
  urls.py            API routing
  tests.py           Backend API tests
  templates/         API test runner page
config/
  settings.py        Django settings
  urls.py            Project routing
docker/
  entrypoint.sh      Container startup script
```

## Operational Commands

Create SuperAdmin:

```bash
python manage.py createsuperadmin \
  --email admin@example.com \
  --password password123 \
  --nama "Admin PILAH"
```

Run migrations:

```bash
python manage.py migrate
```

Collect static files:

```bash
python manage.py collectstatic --noinput
```

Run tests:

```bash
python manage.py test
```

## Nasabah home API (PIL-225)

All endpoints require a Bearer JWT for an active user with role `nasabah`.

| GET endpoint | Response |
| --- | --- |
| `/api/v1/nasabah/me/beranda` | `user`, `keanggotaan`, `bank_sampah`, `saldo`, and up to five `aktivitas_terbaru` |
| `/api/v1/nasabah/me/saldo` | `total_saldo` (decimal string), `updated_at` |
| `/api/v1/nasabah/me/bank-sampah` | Public details of the selected membership's bank |
| `/api/v1/nasabah/me/riwayat` | Paginated `count`, `next`, `previous`, `results`; newest transactions first |

The membership must belong to the authenticated user, have status `approved`,
and be active. Its bank must also have status `active` and be active.
No request can select another user's data. Bank credentials and invite tokens
are excluded from responses. Reads never create or update balances.

Pass `?keanggotaan_id=<UUID>` to select a membership. When omitted, the API uses
the user's only eligible membership. If several are eligible, it returns 422
with `errors.keanggotaan_id` and `errors.pilihan` containing the available IDs
and bank names. Invalid UUIDs also return 422, another user's or missing
membership returns 404, and ineligible memberships return 403.
History supports `page` and `page_size` (default 20, maximum 100); retain the
membership selection when requesting subsequent pages.

Balances without a row return `"0.00"` and `updated_at: null`; empty history
returns an empty list. Activity fields are `id`, `tanggal`, `tipe`, and
`total_nilai`. These represent the transactions available in staging
(currently deposits); this change does not implement withdrawals.

Mobile integration must handle staging's `next_step: "nasabah_dashboard"`,
then load this API to check membership eligibility. Bank status from the
login payload alone is not proof of active membership. The existing mobile
preview is still mock data until its repository/state layer calls these APIs.
This backend branch does not modify the mobile application or login contract.

## Nasabah profile API (PIL-226)

`GET /api/v1/nasabah/me/profil` requires a Bearer JWT for an active user with
role `nasabah`. It returns only `id`, `nama`, `email`, and `role` from the
authenticated account. Query parameters cannot select a different user.
Profile access does not require active bank membership.

Anonymous or invalid-token requests return 401; management roles return 403.
POST, PUT, PATCH, and DELETE return 405. This endpoint does not expose bank
management settings and does not implement profile editing or logout.

Mobile may load this endpoint to refresh the read-only profile; the existing
login response and `GET /api/v1/auth/me` remain unchanged. Staging returns
`nasabah_dashboard` as the nasabah login state, which must be handled by the
mobile router. This backend branch does not modify the mobile application.
PIL-226 is based directly on staging and can be integrated independently of
the PIL-225 backend branch.

## Notes

- This repository is backend-only.
- The included HTML page is an API test utility, not the product interface.
- Docker uses development credentials by default; change secrets before deployment.
- Production Google OAuth requires a real `GOOGLE_CLIENT_ID`.
- Production file storage can be moved from local filesystem to S3, Supabase Storage, or another Django storage backend.
