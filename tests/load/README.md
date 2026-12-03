# PILAH concurrency checks

## PIL-530 production rerun

`journeys.js` now includes isolated synthetic-data checks for operational period
reports and Excel export, Nasabah statement PDF, setoran correction/void,
pencairan draft/batch/confirmation/history, and Pengurus team management. Team
management is included because CPBI-36 (PIL-508) is Done. Nasabah registration
and role-change write journeys remain intentionally absent until CPBI-02 and
CPBI-12 are Done.

The approved rerun uses the `minimal` fixture profile for a maximum of 30 users.
PIL-528 remains open for its deferred full-volume dataset (1,000 members and
10,000 historical setoran); the minimal profile is not evidence for that volume.
This PR adds the production opt-in and guards but does not execute production
traffic. The production run stays gated on rotating credentials that were
accidentally exposed during an earlier inspection, then completing this preflight
and reconfirming the run time. The original approved slot has passed; the operator
selected tonight after preflight passes as an exception to PIL-530's midnight-WIB
default.

The profile creates 21 Pengurus accounts, 9 Nasabah accounts, 21 synthetic
recipient records, and 1,029 historical setoran. The 21 recipient records allow
the 21 Pengurus burst to write to separate members; 1,029 divides evenly over
21 balances and covers every reserved edit and void transaction ID. The normal
`full` profile remains 1,000 members and 10,000 historical setoran for local or
staging runs.

The synthetic bank is created as an active `induk` organization so it stays out
of the customer bank directory. Load-test Nasabah memberships are directly
pre-seeded as approved; this fixture does not represent or measure membership
registration or joining an `induk` bank.

The production runner requires `--production`, the exact
`--confirm-production=PIL-530-PRODUCTION-ONLY`, and `--profile=minimal`. Before
any production API or database access it checks the exact GCP project, region,
Cloud Run service, 100% traffic on the latest ready revision, service URL, Cloud
SQL instance, database, database user, and production settings. The service
description is captured in memory because it contains environment values; output
and reports retain only sanitized deployment metadata. It obtains the database
password in memory for a local Django management command through the Cloud SQL
Auth Proxy. It never writes that password to a file or command argument. Install
the official `cloud-sql-proxy` v2 binary and authenticate `gcloud` before the
run. Production actions fail closed if any target check fails.

Fixture phone fields use unique `LOAD-...` placeholders because the schema
requires unique, non-null values. The load journeys never call the `notify-wa`
endpoint, do not tap a send-receipt action, and create no device tokens. Payout
confirmation uses the internal `tunai` ledger path; it does not trigger an
external payment provider. If the deployed client or backend behavior differs
from this checked-in flow, skip that journey and report it as not tested.

The run is limited to the 10/20/30 matrix and setoran bursts described below.
Keep role switching and Nasabah web out of scope. Only a real-client probe may
run alongside the matching k6 tier, with one virtual user reserved for it.

The source has no create action on `PencairanViewSet`, so direct `POST
/pencairan` is not implemented. The supported create flow in this checkout is
`POST /draft-pencairan` or `/draft-pencairan/batch`, then
`POST /draft-pencairan/{id}/konfirmasi`; the journey checks those routes and
reads bank-scoped payout history. Whether a deployed production instance
accepts any older/direct pencairan write remains unconfirmed. Confirm only
with the PIL-528 synthetic setup; do not test by creating a real payout.

Subissues: [PIL-443](https://linear.app/pilah-2/issue/PIL-443) (baseline),
[PIL-444](https://linear.app/pilah-2/issue/PIL-444) (realistic load),
[PIL-445](https://linear.app/pilah-2/issue/PIL-445) (bursts),
[PIL-446](https://linear.app/pilah-2/issue/PIL-446) (actual clients), and
[PIL-447](https://linear.app/pilah-2/issue/PIL-447) (results).

Execution findings: [25–26 October 2026 evidence](https://linear.app/pilah-2/document/pil-393-staging-load-test-evidence-7086e4575a96).
The 10- and 20-user tiers missed customer-list, picker and Pengurus-history
targets. The first 30-user run stopped after a 15s history timeout; a full retry
completed without HTTP failures but again missed those three read targets
(p95 1.396s, 5.849s and 1.509s). Its row-level balance audit passed, but k6's
131 acknowledged writes did not match 132 database rows. Do not treat that run
as reconciled or repeat higher load until the mismatch and slow reads are
investigated in [PIL-448](https://linear.app/pilah-2/issue/PIL-448).

A virtual user repeatedly uses a session, including reading and typing pauses.
This is a closed workload: slower responses reduce completed work per minute.
Always compare throughput with latency. These are active users, not requests/sec.

| Total users | Pengurus | Nasabah |
|---|---|---|
| 10 | 7 | 3 |
| 20 | 14 | 6 |
| 30 | 21 | 9 |

## Prepare an isolated dataset

Use Python/backend dependencies, k6 **2.3.0**, and authenticated `flyctl`.
Download k6 from Grafana's official GitHub release and verify its release checksum.
Run the commands below from the backend repository. Use a fresh lowercase run ID.

Local and staging targets retain their existing guards. Staging writes are
permitted only when `PILAH_STAGING_DB_HOST` exactly matches `DB_HOST`, both
identifying the staging Neon database. A generic `.neon.tech` host is not enough.
Fixture IDs are deterministic from the run ID; a dedicated named bank is created,
and the command never invokes global reset/flush. The full profile creates 21
Pengurus accounts, 9 Nasabah accounts, 1,000 memberships and 10,000 historical
setoran. The minimal profile reduces memberships and history as described above.
The first nine memberships belong to Nasabah users. Every baseline transaction
is 1 kg at Rp 2,500. Historical prices use the existing price service.

The staging-only helper upload flow remains available for staging fixtures. Do
not use this flow for the production rerun; use the guarded runner after all
production preflight gates pass.

```bash
curl --fail https://pilah-be-staging.fly.dev/healthz
flyctl ssh sftp put --app pilah-be-staging api/management/commands/load_test_data.py /app/api/management/commands/load_test_data.py
flyctl ssh console --app pilah-be-staging -C 'python manage.py load_test_data seed --run-id=example-run --confirm=PIL-393-STAGING-ONLY --manifest=/tmp/pil393-accounts.json'
```

Confirm the staging DB host is distinct from production before staging writes.
Production uses Cloud SQL; Fly staging uses Neon. Do not change deployment
capacity before measuring a baseline. Avoid concurrent deployments or UAT writes
to the synthetic bank. Unmerged helpers uploaded to a VM can disappear on
restart. The runner sends its local fixture and monitor source through SSH for
staging reset/audit/telemetry; it does not change capacity or require a public
testing endpoint.

The remote manifest is owner-only and contains passwords. Download it into a
private directory outside all repositories, then authenticate real sessions:

```bash
mkdir -m 700 /tmp/pil393-private
flyctl ssh sftp get --app pilah-be-staging /tmp/pil393-accounts.json /tmp/pil393-private/accounts.json
chmod 600 /tmp/pil393-private/accounts.json
python tests/load/run.py auth --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-results
```

Authentication uses a 16-second pause and can resume from the saved tokens after
interruption. Do not authenticate twice concurrently. A 429 is a rate-limit result,
not proof of overload; investigate before retrying. Never enable fake Google tokens,
change the rate limit, or generate load against Google's login endpoints.

## Run and interpret

Pass the same account/run/output arguments for every action:

```bash
python tests/load/run.py smoke --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-results
python tests/load/run.py matrix --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-results
python tests/load/run.py burst --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-results
```

Each trial first warms the read paths; these HTTP samples are tagged `warmup` and
excluded from latency thresholds. First-use/startup timings are separate evidence.
Every required measured action must have at least one sample; an empty percentile
cannot produce a passing result.

`smoke` measures one Pengurus and one Nasabah separately for one minute each.
`matrix` runs 10, 20, then 30 users three times each: a one-minute ramp and five minutes
steady, followed by a graceful stop. Ordinary pauses are 3–8 seconds; preparing a
setoran takes 15–30 seconds. One existing Pengurus VU measures permitted logins.
`burst` releases Pengurus saves at one common timestamp while Nasabah read. Both
separate-recipient and shared-recipient cases run three times per level. A latency-only
threshold failure still permits those bounded repetitions at the same level; it
blocks higher levels. Script, HTTP/business or integrity faults stop immediately. Actual
release offsets are recorded; this does not promise perfectly simultaneous arrivals.

Each trial resets only the owned fixture: transactions, payouts, drafts, revisions,
team-removal audit rows and balances; it retains users/sessions and restores the 21
fixture Pengurus plus the original primary role. The extra report/export requests run
once per applicable VU per trial; payout drafts (single and batch), one Rp 1
confirmation, setoran correction/void run once per Pengurus VU, and the transfer,
removal/rejoin team choreography runs once per trial. The fixture audit reconciles
setoran writes, draft counts, payout counts and balances separately. Output folders
must be new, preventing accidental result overwrites. Use `--users 10` (or 20/30) to
repeat an investigated level in a new output directory. No notification delivery
endpoint is called. HTTP redirects are disabled.

Thresholds apply per action to the steady period: reads p95 <1 second; writes and
login p95 <2 seconds; reports and exports p95 <5 seconds; unexpected failures <1%;
integrity faults zero. All HTTP or
business failures abort the current trial conservatively. Investigate before
escalating. A failed or untested level must never be reported as passing. Baseline
and burst percentiles with few samples are diagnostic, not strong statistical claims.

The post-run audit verifies persisted write counts against acknowledged creates,
item totals, payout drafts and payouts, balances after voids/withdrawals, fixture
scope, and idempotency. Never reset after an integrity failure until its evidence has
been preserved. The audit fails closed; no result is a pass without a successful
audit. Reset/cleanup refuse unexpected users or memberships and reset refuses
foreign payout/draft/revision data.

Each folder contains raw tagged samples, k6 summary/exit status, reconciliation,
runner source checksums, deployment snapshots, and CPU/memory/DB telemetry. The
snapshot labels the checked-out runner revision separately from
`deployed_source_revision`; the latter is explicitly unavailable because Fly
machine metadata does not prove which source revision produced the deployed
image. Machine image digests and machine events are retained as deployment
evidence, but are not a substitute for a source revision. Ramp, steady, and
drain samples are tagged separately. Count/minute for completed journeys is
steady journey count divided by five; requests/sec uses steady request count divided
by 300. Report p50/p95/p99 and sample counts per action. Do not pool trials.

The runner records host load averages alongside its logical CPU count to help
identify generator saturation. Record physical runner location/network separately;
its operating system/timezone does not establish its network region.

The staging monitor reads guest CPU/memory and PostgreSQL connections/lock waits
at 15-second intervals. A short lock may occur between samples. Production
snapshots query Cloud Monitoring for Cloud Run CPU, memory, instance count,
requests/latency, and Cloud SQL CPU, memory, connections and waits. These metrics
may arrive late; take a final `snapshot` after the measurement window to capture
delayed samples. Cloud Run services do not expose a direct restart counter, so
the report marks restarts unavailable rather than zero. Missing/empty telemetry
is unavailable evidence, never zero utilization. Before/after machine or revision
configuration alone is not CPU usage. The staging monitor exits within seven
minutes even if its SSH connection is interrupted.

For a bounded approved Cloud Run burst diagnosis, `PILAH_BURST_TELEMETRY=true`
enables route-scoped JSON events for setoran/replay and burst reads; it is off by
default. Events contain fixed action/status labels, middleware-to-response
`app_ms`, and database driver `sql_calls`/`sql_ms` only—no request IDs, paths,
bodies, headers, SQL or parameters. `app_ms` excludes worker wait; compare it with
the same revision's platform latency, but do not treat the difference as queue
time. Cloud Run pending latency is before the instance, not the Gunicorn queue.
Cloud SQL filters use `project_id`, `region`, and composite `database_id` (`project:instance`).
Metrics may be delayed or miss short waits; missing series means unavailable.

## Actual client probes

Use **playwright-cli** for the Pengurus web probe and **agent-device** for the
Nasabah Android probe. Use the released production Android build and record its
version, device and OS; responsive web emulation does not verify native behavior.
Nasabah web is unsupported.

```bash
python tests/load/run.py probe --users 10 --probe-role pengelola --probe-writes 1 --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-probe-web
```

This reserves the last selected account of that role for the real client: Pengurus
index 6/13/20 or Nasabah index 23/26/29 in the manifest, for 10/20/30 respectively.
Run one actual client at a time beside the probe command so total load remains at
the target. During the steady period, measure from click/tap to visible data or
saved confirmation for search, setoran, jadwal and riwayat; Nasabah checks balance,
jadwal and personal riwayat. Use 1 kg of the fixture waste type. Stop at saved
confirmation; do not call `notify-wa` or send a WhatsApp receipt. Declare the
expected actual-client write count with `--probe-writes` (one in this example);
Nasabah read-only probes use zero. The runner adds it to acknowledged k6 creates
when auditing persisted counts.

For production, add `--production --confirm-production PIL-530-PRODUCTION-ONLY
--profile minimal` to every action. Do not pass a production URL; the runner reads
the exact current URL from the verified Cloud Run service. Seed the new fixture
once, authenticate accounts at the existing 16-second pace, then smoke before each
load tier. Use a separate new output directory per action:

```bash
mkdir -m 700 /tmp/pil530-private
python tests/load/run.py seed --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/seed
python tests/load/run.py auth --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/auth
python tests/load/run.py smoke --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/smoke-10
python tests/load/run.py matrix --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --users 10 --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/matrix-10
python tests/load/run.py smoke --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/smoke-20
python tests/load/run.py matrix --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --users 20 --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/matrix-20
python tests/load/run.py smoke --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/smoke-30
python tests/load/run.py matrix --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --users 30 --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/matrix-30
python tests/load/run.py burst --production --confirm-production PIL-530-PRODUCTION-ONLY --profile minimal --users 10 --accounts /tmp/pil530-private/accounts.json --run-id pil530-evening --output /tmp/pil530-results/burst-10
```

Repeat the burst command at `--users 20` and `--users 30` with new output paths.
The burst action runs separate and shared recipients three times each for that
level. Stop on any integrity, isolation or real-user effect; do not continue to a
higher tier after a failed smoke or load level. Repeat the web and Android probe
for each tier while one virtual user is reserved.

Record client build/revision, device/emulator and OS, viewport/browser, network,
runner location, UTC start/end, individual timings, and errors. Target ≤3 seconds
per observed action. A few samples do not establish client p95. Retain synthetic-only
screenshots/recordings and review usability with Tristan before closing PIL-446.

## Report and clean up

PIL-531's report should include each level and repeat, role mix, dataset, thresholds,
per-action samples/latency/failures, throughput, integrity, telemetry, actual-client
observations and evidence paths. Record the evening-window exception to the
midnight-WIB default. Identify the highest passing level separately for
realistic activity and bursts. Link measured bottlenecks to fixes or follow-ups and
repeat affected tests. Note cold starts separately from warm capacity. Never infer
production capacity or capacity above 30 from these runs.

After preserving the evidence and completing all probes:

```bash
python tests/load/run.py audit --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-results
python tests/load/run.py cleanup --accounts /tmp/pil393-private/accounts.json --run-id example-run --output /tmp/pil393-results
```

Cleanup removes the run's synthetic accounts, memberships, schedules, transactions,
payouts/drafts and balances, but preserves its immutable inactive fixture bank, waste
types and price history. This is intentional fixture-safety behavior: these reference/history records
are not recycled or deleted by cleanup. An archived run cannot be reset; use a fresh
run ID for another trial. Remove the private manifests and test browser/device sessions
after cleanup. Do not commit credentials, raw artifacts, local databases, or temporary
helper uploads.
For the production run, pass `--production --confirm-production
PIL-530-PRODUCTION-ONLY --profile minimal` to both `audit` and `cleanup`, and use the
same run ID and account manifest. Reconcile the final audit before cleanup and retain
its sanitized result with the report. The immutable archived bank and price history
remain as documented residual records.
For local validation, set DJANGO_DEBUG=true, PILAH_ENVIRONMENT=local and a disposable DB;
run the harness with that environment's Python interpreter and use the loopback API
URL. Local fixture actions use the same Python interpreter as the harness.

The representative Pengurus journey includes the real active-customer picker request
(`status=aktif&page_size=100`) and calendar dates. Dashboard bootstrap requests are
observed in actual-client probes, rather than repeated on every virtual journey.
Idempotency replay timings are tagged separately from new setoran creation.
