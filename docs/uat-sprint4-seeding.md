# Sprint 4 UAT fixture

The management command creates **one main dataset**: 8 banks and 76 PILAH
password accounts. This is not deployed or run automatically. Credentials
are written to a separate private TSV file; do not commit, log or share it
outside the UAT participants. Every account uses the same operator-supplied
temporary password. These are test credentials, not Google accounts.

## Accounts

Each Nasabah group has ten independent accounts with the same initial state:

- `U-R01`–`U-R10`: A and B approved with deposits, payouts and different
  balances; C rejected; D and H pending; E approved but unavailable; G unused.
- `U-K01`–`U-K10`: D approved, no transactions and no published schedules.
- `U-A01`–`U-A10`: profile complete with no application.
- `U-W01`–`U-W10`: B pending, no approved bank.
- `U-T01`–`U-T10`: C rejected, no approved bank.
- `U-J01`–`U-J10`: A approved; B, D, H pending; C rejected; G unused. This
  group has a Bank A deposit and supports the one-approved-bank history and application scenarios.

`U-P1` and `U-P2` are the two principal Pengurus participant logins (owners of
A and B). `U-P3`/`U-P4` are ordinary Pengurus in A; `U-P5`/`U-P6` start
unattached for invitations. `U-M1`/`U-M2` are Nasabah in A and Pengurus in B;
`U-M3`/`U-M4` are Nasabah in B and ordinary Pengurus in A. `U-S1`–`U-S6` are
supporting owners for C, D, G, H, E and F, not additional UAT participants.

Bank A starts with five Pengurus, so TC_122 (exactly two) and TC_141 (exactly
three) require arranging the team before those cases. Team changes, invitations,
role additions and application submissions change their own prerequisites.
Record results and use another prepared account or restore state before repeats.
No automatic reset is included because it could erase UAT work.

TC_197 needs exactly one selectable bank; existing staging banks can change the
count, so use an isolated dataset/snapshot and confirm the picker. TC_01/08/10,
TC_40–48 and TC_164 require real Google identities or a fresh Google identity;
synthetic `example.test` emails are not mailboxes and cannot log in with Google.
An account genuinely created before multi-role is needed for TC_186. Active-bank
selection may live in the client session; select the bank before each case.

## Running

Set `UAT_SHARED_PASSWORD` securely in the command environment before generating
credentials or resetting accounts. Choose a new password that meets the Django
password policy; do not put it in shell history or commit it. The previously
published shared password is compromised and must be rotated for existing UAT
accounts. In Bash, a private prompt avoids placing the value in shell history:

```sh
read -rs -p "UAT password: " UAT_SHARED_PASSWORD; echo
export UAT_SHARED_PASSWORD
```

Generate the private `.txt` file once outside any repository, apply migrations
to an isolated local SQLite database, and run the command:

```sh
python manage.py seed_uat_sprint4 --generate-credentials-only --credentials-file /secure/path/uat.txt
python manage.py seed_uat_sprint4 --credentials-file /secure/path/uat.txt --dry-run
python manage.py seed_uat_sprint4 --credentials-file /secure/path/uat.txt
```

Local execution requires `DJANGO_DEBUG=true`, a local `PILAH_ENVIRONMENT`, and
SQLite. Staging support requires `DEBUG=false`,
`PILAH_ENVIRONMENT=staging`, `--environment staging`, and
`--confirm SEED-UAT-SPRINT-4-STAGING`. Do not run on staging until the user
explicitly authorizes it. Use a secure transfer mechanism for the credentials
file. `--dry-run` rolls back all fixture rows. Existing fixture IDs or emails
cause the command to stop without overwriting data; no reset is performed.

### Resetting existing passwords

If the fixture accounts already exist, `set_uat_passwords` sets the shared
`UAT_SHARED_PASSWORD` value on every account whose email ends with `@example.test`.
It does not create or delete accounts, and it reports but skips accounts that
already use the password. Update the securely distributed credentials after a
rotation; existing credential files are not rewritten by this command:

```sh
python manage.py set_uat_passwords --dry-run
python manage.py set_uat_passwords
```

Only accounts with the dedicated `@example.test` suffix are touched. Use a
strong password and restrict access to environments containing these accounts.

### Production (manual only)

Run inside the production runtime with `DEBUG=false` and
`PILAH_ENVIRONMENT=production`.

Use the shared password from `--generate-credentials-only`. Keep the
same account codes and `example.test` addresses. Back up the database and start
with:

```sh
python manage.py seed_uat_sprint4 --environment production \
  --confirm SEED-UAT-SPRINT-4-PRODUCTION \
  --credentials-file /secure/path/uat.txt --dry-run
```

Only after reviewing the successful rollback on the intended target, rerun
without `--dry-run`. No automatic cleanup or deployment hook is provided.

## UAT execution considerations

All 76 UAT accounts share the operator-supplied temporary password. Use them
only on an access-restricted staging instance, distribute the credential file
and individual print copies privately, and remove or disable these fixture
accounts when UAT is over. Do not attach credentials to a public
pull request. The existing password-login limit is five requests per minute per
client IP; stagger sign-ins on shared Wi-Fi, especially when switching accounts.
The fixture changes balances and memberships, so do not run it against a live
staging database until the user separately authorizes seeding.
