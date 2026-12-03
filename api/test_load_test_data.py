import json
import os
import stat
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection as db_connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from api.management.commands.load_test_data import (
    CONFIRMATION,
    PRODUCTION_CONFIRMATION,
    PRODUCTION_INSTANCE,
    Command,
    fixture_id,
)
from api.models import (
    BankSampah,
    DetailTransaksi,
    DraftPencairan,
    DraftPencairanItem,
    HargaSampah,
    JadwalKegiatan,
    JenisSampah,
    Nasabah,
    Pencairan,
    PencairanRevisi,
    PengurusUtamaChangeLog,
    Saldo,
    Transaksi,
    TransaksiRevisi,
    User,
)


@override_settings(DEBUG=True, PILAH_ENVIRONMENT="local")
class LoadTestDataTests(TransactionTestCase):
    def command(self, action: str, **kwargs: object) -> dict[str, Any]:
        output = StringIO()
        call_command(
            "load_test_data",
            action,
            run_id="test-pil-393",
            confirm=CONFIRMATION,
            stdout=output,
            **kwargs,
        )
        data: dict[str, Any] = json.loads(output.getvalue())
        return data

    def test_unknown_profile_is_rejected_through_public_command(self) -> None:
        with self.assertRaisesMessage(CommandError, "Unknown fixture profile"):
            self.command("audit", profile="unknown")

    def test_production_and_invalid_targets_are_rejected_before_writes(self) -> None:
        for environment in ("production", "staging", "anything"):
            with (
                self.subTest(environment=environment),
                self.settings(
                    DEBUG=False,
                    PILAH_ENVIRONMENT=environment,
                ),
            ):
                with self.assertRaises(CommandError):
                    self.command("cleanup")
        with self.assertRaises(CommandError):
            self.command("seed")
        self.assertEqual(BankSampah.objects.count(), 0)

    def test_seed_and_cleanup_support_database_schema_at_migration_0041(self) -> None:
        run_id = "legacy-pil-530"
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            executor = MigrationExecutor(db_connection)
            latest = executor.loader.graph.leaf_nodes()
            executor.migrate([("api", "0041_pengurus_dikeluarkan")])
            try:
                output = StringIO()
                call_command(
                    "load_test_data",
                    "seed",
                    run_id=run_id,
                    confirm=CONFIRMATION,
                    manifest=manifest,
                    profile="minimal",
                    stdout=output,
                )
                self.assertEqual(json.loads(output.getvalue())["run_id"], run_id)
                manifest_data = json.loads(manifest.read_text())
                self.assertEqual(len(manifest_data["accounts"]), 30)

                legacy_executor = MigrationExecutor(db_connection)
                legacy_apps = legacy_executor.loader.project_state(
                    nodes=list(legacy_executor.loader.applied_migrations)
                ).apps
                LegacyUser = legacy_apps.get_model("api", "User")
                self.assertNotIn(
                    "roles",
                    {field.name for field in LegacyUser._meta.local_concrete_fields},
                )
                self.assertEqual(
                    LegacyUser.objects.filter(
                        pk__in=[account["id"] for account in manifest_data["accounts"]]
                    ).count(),
                    30,
                )

                cleanup_output = StringIO()
                call_command(
                    "load_test_data",
                    "cleanup",
                    run_id=run_id,
                    confirm=CONFIRMATION,
                    manifest=manifest,
                    profile="minimal",
                    stdout=cleanup_output,
                )
                self.assertTrue(json.loads(cleanup_output.getvalue())["cleaned"])
            finally:
                MigrationExecutor(db_connection).migrate(latest)

    def test_seed_supports_applied_user_schema_with_roles_field(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            schema_fields = (
                MigrationExecutor(db_connection)
                .loader.project_state(nodes=[("api", "0042_user_roles")])
                .apps.get_model("api", "User")
                ._meta.local_concrete_fields
            )

            class MigratedUser:
                _meta = SimpleNamespace(
                    db_table=User._meta.db_table,
                    local_concrete_fields=schema_fields,
                )

                def __init__(self, **data: Any) -> None:
                    self.__dict__.update(data)

            loader = MagicMock(applied_migrations={("api", "0042_user_roles")})
            loader.project_state.return_value.apps.get_model.return_value = MigratedUser
            queryset = MagicMock()
            queryset.bulk_create.side_effect = RuntimeError("stop after user bulk-create")
            columns = [SimpleNamespace(name=field.column) for field in schema_fields]

            with (
                patch(
                    "api.management.commands.load_test_data.MigrationLoader",
                    return_value=loader,
                ),
                patch(
                    "api.management.commands.load_test_data.connection.introspection.get_table_description",
                    return_value=columns,
                ),
                patch("api.management.commands.load_test_data.QuerySet", return_value=queryset),
                self.assertRaisesMessage(RuntimeError, "stop after user bulk-create"),
            ):
                self.command("seed", manifest=manifest, profile="minimal")

            users = queryset.bulk_create.call_args.args[0]
            self.assertEqual(queryset.bulk_create.call_args.kwargs["batch_size"], 500)
            self.assertEqual(len(users), 30)
            self.assertEqual(users[0].roles, [User.Role.PENGELOLA])
            self.assertEqual(users[-1].roles, [User.Role.NASABAH])
            self.assertFalse(manifest.exists())

        self.assertEqual(BankSampah.objects.count(), 0)

    def test_seed_rejects_database_without_applied_migrations(self) -> None:
        loader = MagicMock(applied_migrations=set())
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            with (
                patch(
                    "api.management.commands.load_test_data.MigrationLoader", return_value=loader
                ),
                self.assertRaisesMessage(
                    CommandError, "Database has no applied migrations; refusing fixture"
                ),
            ):
                self.command("seed", manifest=manifest, profile="minimal")

        self.assertEqual(BankSampah.objects.count(), 0)

    def test_seed_rejects_applied_migrations_without_user_model(self) -> None:
        loader = MagicMock(applied_migrations={("api", "0041_pengurus_dikeluarkan")})
        loader.project_state.side_effect = LookupError("missing model")
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            with (
                patch(
                    "api.management.commands.load_test_data.MigrationLoader", return_value=loader
                ),
                self.assertRaisesMessage(
                    CommandError, "Applied migrations do not define the user model"
                ),
            ):
                self.command("seed", manifest=manifest, profile="minimal")

        self.assertEqual(BankSampah.objects.count(), 0)

    def test_seed_refuses_user_table_that_disagrees_with_applied_schema(self) -> None:
        run_id = uuid4().hex
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            loader = MagicMock(applied_migrations={("api", "0041_pengurus_dikeluarkan")})
            schema_user = SimpleNamespace(
                _meta=SimpleNamespace(
                    db_table="api_user",
                    local_concrete_fields=[SimpleNamespace(column="expected_column")],
                )
            )
            loader.project_state.return_value.apps.get_model.return_value = schema_user
            with (
                patch(
                    "api.management.commands.load_test_data.MigrationLoader", return_value=loader
                ),
                patch(
                    "api.management.commands.load_test_data.connection.introspection.get_table_description",
                    return_value=[SimpleNamespace(name="unexpected_column")],
                ),
                self.assertRaisesMessage(
                    CommandError,
                    "User table does not match its applied migration state; refusing fixture",
                ),
            ):
                call_command(
                    "load_test_data",
                    "seed",
                    run_id=run_id,
                    confirm=CONFIRMATION,
                    manifest=manifest,
                    profile="minimal",
                    stdout=StringIO(),
                )

        self.assertEqual(BankSampah.objects.count(), 0)
        self.assertFalse(manifest.exists())

    def test_database_target_validation_allows_only_local_targets_or_staging_neon(self) -> None:
        base = {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
            "HOST": "",
        }
        for engine, host in (
            ("django.db.backends.sqlite3", ""),
            ("django.db.backends.sqlite3", "localhost"),
            ("django.db.backends.postgresql", "127.0.0.1"),
            ("django.db.backends.postgresql", "::1"),
            ("django.db.backends.postgresql", "db"),
        ):
            with (
                self.subTest(engine=engine, host=host),
                override_settings(DATABASES={"default": {**base, "ENGINE": engine, "HOST": host}}),
            ):
                Command._validate_request("run", "audit", None, {"confirm": CONFIRMATION})

        for engine, host, environment, debug in (
            ("django.db.backends.postgresql", "remote.example.com", "local", True),
            ("django.db.backends.postgresql", "10.0.0.1", "local", True),
            ("django.db.backends.mysql", "localhost", "local", True),
            ("django.db.backends.postgresql", "remote.example.com", "staging", False),
        ):
            with (
                self.subTest(host=host),
                override_settings(
                    DATABASES={"default": {**base, "ENGINE": engine, "HOST": host}},
                    PILAH_ENVIRONMENT=environment,
                    PILAH_STAGING_DB_HOST="",
                    DEBUG=debug,
                ),
                self.assertRaises(CommandError),
            ):
                Command._validate_request("run", "audit", None, {"confirm": CONFIRMATION})
        for staging_host in ("", "other.example.neon.tech"):
            with (
                self.subTest(staging_host=staging_host),
                override_settings(
                    DATABASES={
                        "default": {
                            **base,
                            "ENGINE": "django.db.backends.postgresql",
                            "HOST": "db.example.neon.tech",
                        }
                    },
                    PILAH_ENVIRONMENT="staging",
                    PILAH_STAGING_DB_HOST=staging_host,
                    DEBUG=False,
                ),
                self.assertRaises(CommandError),
            ):
                Command._validate_request("run", "audit", None, {"confirm": CONFIRMATION})
        with override_settings(
            DATABASES={
                "default": {
                    **base,
                    "ENGINE": "django.db.backends.postgresql",
                    "HOST": "db.example.neon.tech",
                }
            },
            PILAH_ENVIRONMENT="staging",
            PILAH_STAGING_DB_HOST="db.example.neon.tech",
            DEBUG=False,
        ):
            Command._validate_request("run", "audit", None, {"confirm": CONFIRMATION})

    def test_production_fixture_requires_exact_opt_in_and_cloud_sql_target(self) -> None:
        with TemporaryDirectory(prefix="pil530-cloud-sql-") as socket_root:
            socket_host = f"{socket_root}/{PRODUCTION_INSTANCE}"
            database = {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "pilah",
                "USER": "pilah",
                "HOST": socket_host,
                "PORT": "5432",
            }
            options = {
                "confirm": PRODUCTION_CONFIRMATION,
                "profile": "minimal",
                "production_instance": PRODUCTION_INSTANCE,
            }
            with (
                override_settings(
                    DEBUG=False,
                    PILAH_ENVIRONMENT="production",
                    DATABASES={"default": database},
                ),
                patch.dict(
                    "os.environ",
                    {
                        "PILAH_LOAD_TEST_DB_INSTANCE": PRODUCTION_INSTANCE,
                        "PILAH_LOAD_TEST_DB_HOST": socket_host,
                        "PILAH_LOAD_TEST_SOCKET_ROOT": socket_root,
                    },
                ),
            ):
                Command._validate_request("prod-run", "audit", None, options)
                invalid_socket_root = str(Path(socket_root) / "missing")
                with (
                    patch.dict("os.environ", {"PILAH_LOAD_TEST_SOCKET_ROOT": invalid_socket_root}),
                    self.assertRaises(CommandError),
                ):
                    Command._validate_request("prod-run", "audit", None, options)
                rejected = (
                    {**options, "confirm": CONFIRMATION},
                    {**options, "profile": "full"},
                    {**options, "production_instance": "wrong-project:region:db"},
                )
                for invalid_options in rejected:
                    with self.subTest(options=invalid_options), self.assertRaises(CommandError):
                        Command._validate_request("prod-run", "audit", None, invalid_options)

            with (
                override_settings(
                    DEBUG=False,
                    PILAH_ENVIRONMENT="production",
                    DATABASES={"default": {**database, "NAME": "other"}},
                ),
                patch.dict(
                    "os.environ",
                    {
                        "PILAH_LOAD_TEST_DB_INSTANCE": PRODUCTION_INSTANCE,
                        "PILAH_LOAD_TEST_DB_HOST": socket_host,
                        "PILAH_LOAD_TEST_SOCKET_ROOT": socket_root,
                    },
                ),
                self.assertRaises(CommandError),
            ):
                Command._validate_request("prod-run", "audit", None, options)

    def test_staging_guard_reads_host_allowlist_from_environment_without_updated_settings(
        self,
    ) -> None:
        legacy_settings = SimpleNamespace(
            DATABASES={
                "default": {
                    "ENGINE": "django.db.backends.postgresql",
                    "HOST": "db.example.neon.tech",
                }
            },
            DEBUG=False,
            PILAH_ENVIRONMENT="staging",
        )
        with (
            patch("api.management.commands.load_test_data.settings", legacy_settings),
            patch.dict(os.environ, {"PILAH_STAGING_DB_HOST": "db.example.neon.tech"}),
        ):
            Command._validate_request("run", "audit", None, {"confirm": CONFIRMATION})

    def test_seed_refuses_credentials_manifest_inside_git_worktree(self) -> None:
        with TemporaryDirectory() as folder:
            checkout = Path(folder) / "checkout"
            checkout.mkdir()
            (checkout / ".git").mkdir()
            manifest = checkout / "accounts.json"
            with self.assertRaisesMessage(CommandError, "outside Git worktrees"):
                self.command("seed", manifest=manifest)
            self.assertFalse(manifest.exists())
            self.assertEqual(BankSampah.objects.count(), 0)

    def test_seed_refuses_manifest_in_group_or_world_writable_directory(self) -> None:
        with TemporaryDirectory() as folder:
            manifest_dir = Path(folder) / "shared"
            manifest_dir.mkdir(mode=0o777)
            manifest_dir.chmod(0o777)
            manifest = manifest_dir / "accounts.json"

            with self.assertRaisesMessage(CommandError, "private directory"):
                self.command("seed", manifest=manifest, profile="minimal")

            self.assertFalse(manifest.exists())
            self.assertEqual(BankSampah.objects.count(), 0)

    def test_seed_refuses_manifest_when_parent_directory_is_missing(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "missing" / "accounts.json"
            with self.assertRaisesMessage(CommandError, "private directory"):
                self.command("seed", manifest=manifest, profile="minimal")

            self.assertFalse(manifest.parent.exists())
            self.assertEqual(BankSampah.objects.count(), 0)

    def test_validation_rejects_invalid_run_ids_confirmation_and_seed_paths(self) -> None:
        with TemporaryDirectory() as folder:
            existing = Path(folder) / "existing.json"
            existing.touch()
            for action, options in (
                ("cleanup", {"run_id": "../invalid"}),
                ("cleanup", {"confirm": "wrong"}),
                ("seed", {"manifest": None}),
                ("seed", {"manifest": Path("relative.json")}),
                ("seed", {"manifest": existing}),
            ):
                with self.subTest(action=action, options=options), self.assertRaises(CommandError):
                    command_options: dict[str, object] = {
                        "run_id": "test-pil-393",
                        "confirm": CONFIRMATION,
                    }
                    command_options.update(options)
                    call_command(
                        "load_test_data",
                        action,
                        **command_options,
                    )
        self.assertFalse(BankSampah.objects.exists())

    def test_full_fixture_journeys_reset_audit_and_scoped_cleanup(self) -> None:
        other = BankSampah.objects.create(nama="Unrelated UAT bank", no_hp_pic="")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            baseline = self.command("seed", manifest=path)
            manifest = json.loads(path.read_text())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(baseline["customers"], 1000)
            self.assertEqual(len(manifest["staff_ids"]), 21)
            self.assertEqual(len(manifest["edit_transaction_ids"]), 21)
            self.assertEqual(len(manifest["void_transaction_ids"]), 21)
            price = HargaSampah.objects.get(bank_sampah_id=fixture_id("test-pil-393", "bank"))
            self.assertLessEqual(price.berlaku_mulai, timezone.now())
            self.assertGreater(price.berlaku_mulai, timezone.now() - timedelta(days=1))
            self.assertEqual(Transaksi.objects.count(), 10000)
            self.assertEqual(User.objects.count(), 30)
            self.assertEqual(Saldo.objects.filter(total_saldo=25000).count(), 1000)
            telemetry = self.command("telemetry")
            if db_connection.vendor == "postgresql":
                self.assertEqual(set(telemetry), {"connections", "active", "waiting_for_lock"})
                self.assertTrue(all(isinstance(value, int) for value in telemetry.values()))
            else:
                self.assertEqual(
                    telemetry,
                    {"database_metrics": "unavailable for non-PostgreSQL database"},
                )
            with self.assertRaises(CommandError):
                self.command("seed", manifest=Path(folder) / "accounts-again.json")
            client: Any = APIClient()
            for index, endpoints in (
                (0, ("nasabah?search=Load", "jenis-sampah", "jadwal", "aktivitas")),
                (21, ("nasabah/me/beranda", "nasabah/me/saldo", "jadwal", "nasabah/me/riwayat")),
            ):
                account = manifest["accounts"][index]
                login = client.post(
                    "/api/v1/auth/login",
                    {
                        "email": account["email"],
                        "password": account["password"],
                    },
                    format="json",
                )
                self.assertEqual(login.status_code, 200, login.data)
                client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access_token']}")
                for endpoint in endpoints:
                    response = client.get(f"/api/v1/{endpoint}")
                    self.assertEqual(response.status_code, 200, response.data)
            client.force_authenticate(User.objects.get(pk=manifest["accounts"][0]["id"]))
            search = client.get("/api/v1/nasabah?search=Load%20Nasabah%200777")
            self.assertEqual(search.data["count"], 1)
            self.assertEqual(
                search.data["results"][0]["id"], str(fixture_id("test-pil-393", "nasabah", 777))
            )
            payload = {
                "nasabah_id": manifest["recipient_ids"][0],
                "items": [{"jenis_sampah_id": manifest["jenis_id"], "berat": "1.000"}],
            }
            key = str(uuid4())
            first = client.post(
                "/api/v1/transaksi", payload, format="json", HTTP_IDEMPOTENCY_KEY=key
            )
            replay = client.post(
                "/api/v1/transaksi", payload, format="json", HTTP_IDEMPOTENCY_KEY=key
            )
            self.assertEqual(first.status_code, 201, first.data)
            self.assertEqual(replay.status_code, 200, replay.data)
            self.assertEqual(first.data["id"], replay.data["id"])
            self.assertEqual(self.command("audit", expected_writes=1)["new_writes"], 1)
            with self.assertRaisesMessage(CommandError, "Expected 2"):
                self.command("audit", expected_writes=2)
            member = Nasabah.objects.get(pk=manifest["recipient_ids"][0])
            Saldo.objects.filter(nasabah=member).update(total_saldo=1)
            with self.assertRaisesMessage(CommandError, "Incorrect balance"):
                self.command("audit", expected_writes=1)
            self.assertEqual(self.command("reset")["new_writes"], 0)
            self.assertTrue(
                User.objects.get(pk=manifest["accounts"][0]["id"]).check_password(
                    manifest["accounts"][0]["password"],
                )
            )
            cleanup = self.command("cleanup")
            with self.assertRaisesMessage(CommandError, "Fixture bank is archived"):
                self.command("reset")
            self.assertEqual(cleanup["retained_immutable_prices"], 1)
            self.assertSetEqual(
                set(BankSampah.objects.values_list("id", flat=True)),
                {other.id, fixture_id("test-pil-393", "bank")},
            )
            archived_bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
            self.assertFalse(archived_bank.is_active)
            jenis = JenisSampah.objects.get(pk=fixture_id("test-pil-393", "jenis"))
            self.assertFalse(jenis.is_active)
            self.assertEqual(HargaSampah.objects.filter(bank_sampah=archived_bank).count(), 1)
            self.assertFalse(User.objects.exists())
            self.assertFalse(Transaksi.objects.exists())

    def test_minimal_profile_keeps_load_users_and_reserved_write_journeys(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            seeded = self.command("seed", manifest=path, profile="minimal")
            manifest = json.loads(path.read_text())

            self.assertEqual((seeded["customers"], seeded["history"]), (21, 1029))
            self.assertEqual((len(manifest["accounts"]), len(manifest["staff_ids"])), (30, 21))
            self.assertEqual(len(manifest["recipient_ids"]), 21)
            self.assertEqual(
                (len(manifest["edit_transaction_ids"]), len(manifest["void_transaction_ids"])),
                (21, 21),
            )
            self.assertEqual(manifest["fixture_profile"], "minimal")
            self.assertEqual(Transaksi.objects.count(), 1029)
            phones = list(Nasabah.objects.values_list("no_hp", flat=True))
            self.assertEqual(len(set(phones)), 21)
            self.assertTrue(all(value.startswith("LOAD-") for value in phones))
            self.assertEqual(Saldo.objects.filter(total_saldo=122500).count(), 21)

            self.assertEqual(self.command("audit", profile="minimal")["integrity_errors"], 0)
            reset = self.command("reset", profile="minimal")
            self.assertEqual((reset["customers"], reset["history"]), (21, 1029))

            bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
            bank.invite_token = "stale-load-invite"
            bank.save(update_fields=["invite_token"])
            self.command("reset", profile="minimal")
            bank.refresh_from_db()
            self.assertEqual(bank.invite_token, "")

            self.command("cleanup", profile="minimal")

    def test_pil529_synthetic_journeys_are_scoped_and_resettable(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            self.command("seed", manifest=path)
            manifest = json.loads(path.read_text())
        fixture_bank = BankSampah.objects.get(pk=manifest["bank_id"])
        self.assertEqual(fixture_bank.jenis_organisasi, BankSampah.OrganizationType.INDUK)
        member_account = manifest["accounts"][21]
        member_login = APIClient().post(
            "/api/v1/auth/login",
            {"email": member_account["email"], "password": member_account["password"]},
            format="json",
        )
        self.assertEqual(member_login.status_code, 200, member_login.data)
        self.assertEqual(member_login.data["user"]["id"], member_account["id"])
        self.assertEqual(member_login.data["user"]["bank_sampah_id"], manifest["bank_id"])
        client: Any = APIClient()
        owner = User.objects.get(pk=manifest["accounts"][0]["id"])
        client.force_authenticate(owner)

        team = client.get("/api/v1/team")
        self.assertEqual(team.status_code, 200)
        self.assertEqual(
            {member["id"] for member in team.data["members"]}, set(manifest["staff_ids"])
        )
        invite = client.post("/api/v1/team/invite")
        self.assertEqual(invite.status_code, 201)
        successor = User.objects.get(pk=manifest["staff_ids"][1])
        transfer = client.post("/api/v1/team/transfer", {"id": str(successor.id)}, format="json")
        self.assertTrue(
            next(row for row in transfer.data["members"] if row["id"] == str(successor.id))[
                "is_primary_pengelola"
            ]
        )
        successor.refresh_from_db()
        client.force_authenticate(successor)
        transfer_back = client.post("/api/v1/team/transfer", {"id": str(owner.id)}, format="json")
        self.assertTrue(
            next(row for row in transfer_back.data["members"] if row["id"] == str(owner.id))[
                "is_primary_pengelola"
            ]
        )
        client.force_authenticate(owner)
        removed = User.objects.get(pk=manifest["staff_ids"][2])
        self.assertEqual(client.delete(f"/api/v1/team/{removed.id}").status_code, 204)
        invite = client.post("/api/v1/team/invite")
        client.force_authenticate(removed)
        joined = client.post(
            "/api/v1/invites/accept", {"token": invite.data["token"]}, format="json"
        )
        self.assertEqual(joined.data["bank_sampah_id"], manifest["bank_id"])

        client.force_authenticate(owner)
        batch = client.post(
            "/api/v1/draft-pencairan/batch",
            {"nasabah_ids": manifest["recipient_ids"][:2], "nama": "PIL-529 batch"},
            format="json",
        )
        self.assertEqual(batch.status_code, 201, batch.data)
        self.assertEqual(
            {row["nasabah_id"] for row in batch.data["items"]}, set(manifest["recipient_ids"][:2])
        )
        single = client.post(
            "/api/v1/draft-pencairan",
            {"items": [{"nasabah_id": manifest["recipient_ids"][0], "nominal": "1"}]},
            format="json",
        )
        self.assertEqual(single.status_code, 201, single.data)
        confirmed = client.post(f"/api/v1/draft-pencairan/{single.data['id']}/konfirmasi")
        self.assertEqual(confirmed.data["status"], "dikonfirmasi")
        payout = client.get("/api/v1/pencairan?page=1")
        self.assertEqual(payout.status_code, 200)
        row = next(
            (item for item in payout.data["results"] if str(item["draft_id"]) == single.data["id"]),
            None,
        )
        self.assertIsNotNone(row, payout.data)
        assert row is not None
        self.assertEqual(row["bank_sampah_id"], manifest["bank_id"])
        history = client.get(f"/api/v1/pencairan/{row['id']}/riwayat")
        self.assertEqual(history.data["pencairan"]["id"], row["id"])

        correction = client.patch(
            f"/api/v1/transaksi/{manifest['edit_transaction_ids'][0]}",
            {"alasan": "PIL-529 fixture correction", "catatan": "Corrected fixture"},
            format="json",
        )
        self.assertEqual(correction.status_code, 200, correction.data)
        void = client.post(
            f"/api/v1/transaksi/{manifest['void_transaction_ids'][0]}/batalkan",
            {"alasan": "PIL-529 fixture void"},
            format="json",
        )
        self.assertEqual(void.data["status"], "dibatalkan")
        period = client.get("/api/v1/aktivitas", {"periode": "semua"})
        self.assertEqual(period.status_code, 200)
        self.assertGreater(period.data["summary"]["jumlah_transaksi"], 0)
        excel = client.get("/api/v1/transaksi/export", {"periode": "semua"})
        self.assertEqual(
            excel["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

        member_user = User.objects.get(pk=manifest["accounts"][21]["id"])
        client.force_authenticate(member_user)
        own_bank = client.get("/api/v1/nasabah/me/bank-sampah")
        self.assertEqual(own_bank.data["id"], manifest["bank_id"])
        directory = client.get("/api/v1/bank-sampah")
        self.assertEqual(directory.status_code, 200)
        self.assertNotIn(manifest["bank_id"], {row["id"] for row in directory.data})
        pdf = client.get("/api/v1/nasabah/me/riwayat/export-pdf")
        self.assertEqual(pdf["Content-Type"], "application/pdf")

        self.assertEqual(
            self.command("audit", expected_writes=0, expected_drafts=2, expected_payouts=1)[
                "integrity_errors"
            ],
            0,
        )
        reset = self.command("reset")
        self.assertEqual((reset["payout_drafts"], reset["payouts"]), (0, 0))
        self.assertTrue(
            User.objects.filter(
                pk=owner.pk, bank_sampah_id=fixture_id("test-pil-393", "bank")
            ).exists()
        )
        self.command("cleanup")

    def test_audit_rejects_inconsistent_fixture_rows(self) -> None:
        with TemporaryDirectory() as folder:
            self.command("seed", manifest=Path(folder) / "accounts.json")
        run_id = "test-pil-393"
        bank = BankSampah.objects.get(pk=fixture_id(run_id, "bank"))
        User.objects.create_user(
            email=f"extra@{run_id}.load.invalid",
            nama="Extra fixture user",
            bank_sampah=bank,
        )
        foreign_bank = BankSampah.objects.create(nama="Outside bank", no_hp_pic="")
        foreign_member = Nasabah.objects.create(
            bank_sampah=foreign_bank,
            nomor="FOREIGN-1",
            nama="Outside member",
            no_hp="",
            email="outside@example.invalid",
        )
        transaction = Transaksi.objects.filter(bank_sampah=bank).first()
        assert transaction is not None
        draft = DraftPencairan.objects.create(
            bank_sampah=bank,
            dibuat_oleh_id=fixture_id(run_id, "user", 0),
            diubah_oleh_id=fixture_id(run_id, "user", 0),
        )
        DraftPencairanItem.objects.create(draft=draft, nasabah=foreign_member, nominal=1)
        transaction.nasabah = foreign_member
        transaction.catatan = "manual write without key"
        transaction.save(update_fields=["nasabah", "catatan"])
        detail = DetailTransaksi.objects.filter(transaksi=transaction).first()
        assert detail is not None
        detail.subtotal += 1
        detail.harga_snapshot = 1
        detail.save(update_fields=["subtotal", "harga_snapshot"])

        with self.assertRaises(CommandError) as raised:
            Command().audit(run_id, expected_writes=1, expected_drafts=2, expected_payouts=1)
        message = str(raised.exception)
        for expected in (
            "Expected 1 new writes, found 0",
            "Expected 2 payout drafts, found 1",
            "Expected 1 payouts, found 0",
            "Fixture account/customer count changed",
            "Cross-bank payout recipient found",
            "Transaction and item totals differ",
            "Item amount differs from fixture price and weight",
            "Cross-bank recipient found",
            "A new write lacks an idempotency key",
            "Incorrect balance",
        ):
            self.assertIn(expected, message)

    def test_audit_detects_duplicate_idempotency_keys_despite_database_constraint(self) -> None:
        rows = MagicMock()
        rows.count.return_value = 10000
        rows.annotate.return_value.exclude.return_value.exists.return_value = False
        rows.filter.return_value.exists.return_value = False
        cross_bank = MagicMock()
        cross_bank.exists.return_value = False
        no_key = MagicMock()
        no_key.filter.return_value.exists.return_value = False
        duplicate = MagicMock()
        duplicate.values.return_value.annotate.return_value.filter.return_value.exists.return_value = True
        rows.exclude.side_effect = [cross_bank, no_key, duplicate]
        members = MagicMock()
        members.count.return_value = 1000
        members.annotate.return_value.select_related.return_value = []
        users = MagicMock()
        users.count.return_value = 30
        details = MagicMock()
        details.exclude.return_value.exists.return_value = False
        with (
            patch.object(Transaksi.objects, "filter", return_value=rows),
            patch.object(Nasabah.objects, "filter", return_value=members),
            patch.object(User.objects, "filter", return_value=users),
            patch.object(DetailTransaksi.objects, "filter", return_value=details),
            self.assertRaisesMessage(CommandError, "Duplicate idempotency key"),
        ):
            Command().audit("test-pil-393", expected_writes=None)

    def test_postgres_telemetry_reports_connections_and_lock_waits(self) -> None:
        connection = MagicMock(vendor="postgresql")
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (8, 2, 1)
        with patch("api.management.commands.load_test_data.connection", connection):
            self.assertEqual(
                Command.telemetry(),
                {"connections": 8, "active": 2, "waiting_for_lock": 1},
            )
        connection.cursor.return_value.__enter__.return_value.execute.assert_called_once()

    def test_non_postgres_telemetry_reports_unavailable_metrics(self) -> None:
        connection = MagicMock(vendor="sqlite")
        with patch("api.management.commands.load_test_data.connection", connection):
            self.assertEqual(
                Command.telemetry(),
                {"database_metrics": "unavailable for non-PostgreSQL database"},
            )
        connection.cursor.assert_not_called()

    def test_reset_guards_reject_foreign_records_and_changed_team(self) -> None:
        run_id = "test-pil-393"
        bank_id = fixture_id(run_id, "bank")

        with patch.object(Pencairan.objects, "filter") as payout_filter:
            Command()._guard_payouts_and_drafts(run_id, bank_id, "reset")
            payout_filter.assert_not_called()

        def query(exists: bool = False) -> MagicMock:
            result = MagicMock()
            result.exclude.return_value.exists.return_value = exists
            return result

        with self.assertRaisesMessage(CommandError, "Foreign payout found"):
            with patch.object(Pencairan.objects, "filter", return_value=query(True)):
                Command().reset_activity(run_id, bank_id)

        with self.assertRaisesMessage(CommandError, "Foreign payout draft found"):
            with (
                patch.object(Pencairan.objects, "filter", return_value=query()),
                patch.object(DraftPencairan.objects, "filter", return_value=query(True)),
            ):
                Command().reset_activity(run_id, bank_id)

        with self.assertRaisesMessage(CommandError, "Foreign setoran revision found"):
            with (
                patch.object(Pencairan.objects, "filter", return_value=query()),
                patch.object(DraftPencairan.objects, "filter", return_value=query()),
                patch.object(DraftPencairanItem.objects, "filter", return_value=query()),
                patch.object(TransaksiRevisi.objects, "filter", return_value=query(True)),
            ):
                Command().reset_activity(run_id, bank_id)

        with self.assertRaisesMessage(CommandError, "Foreign payout/team revision found"):
            with (
                patch.object(Pencairan.objects, "filter", return_value=query()),
                patch.object(DraftPencairan.objects, "filter", return_value=query()),
                patch.object(DraftPencairanItem.objects, "filter", return_value=query()),
                patch.object(TransaksiRevisi.objects, "filter", return_value=query()),
                patch.object(PencairanRevisi.objects, "filter", return_value=query(True)),
            ):
                Command().reset_activity(run_id, bank_id)

        with self.assertRaisesMessage(CommandError, "Fixture team changed"):
            with patch.object(User.objects, "filter", return_value=query()):
                Command().restore_team(run_id, bank_id)

    def test_reset_removes_fixture_payouts_and_drafts_before_reseeding(self) -> None:
        with TemporaryDirectory() as folder:
            self.command("seed", manifest=Path(folder) / "accounts.json")
        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        member = Nasabah.objects.filter(bank_sampah=bank).first()
        assert member is not None
        user = User.objects.get(pk=fixture_id("test-pil-393", "user", 0))
        draft = DraftPencairan.objects.create(bank_sampah=bank, dibuat_oleh=user, diubah_oleh=user)
        DraftPencairanItem.objects.create(draft=draft, nasabah=member, nominal=1)
        Pencairan.objects.create(
            bank_sampah=bank,
            nasabah=member,
            dicatat_oleh=user,
            nominal=1,
            metode=Pencairan.Metode.TUNAI,
            saldo_sebelum=25000,
            saldo_sesudah=24999,
            draft=draft,
        )

        reset = self.command("reset")

        self.assertEqual(reset["payouts"], 0)
        self.assertEqual(reset["payout_drafts"], 0)
        self.assertFalse(Pencairan.objects.filter(bank_sampah=bank).exists())
        self.assertFalse(DraftPencairan.objects.filter(bank_sampah=bank).exists())
        self.assertEqual(Transaksi.objects.filter(bank_sampah=bank).count(), 10000)
        self.assertTrue(BankSampah.objects.filter(pk=bank.pk).exists())
        self.command("cleanup")

    def test_cleanup_refuses_payout_referencing_fixture_user_from_other_bank(self) -> None:
        with TemporaryDirectory() as folder:
            self.command("seed", manifest=Path(folder) / "accounts.json")
        fixture_user = User.objects.get(pk=fixture_id("test-pil-393", "user", 0))
        other_bank = BankSampah.objects.create(nama="Other bank", no_hp_pic="")
        other_member = Nasabah.objects.create(
            bank_sampah=other_bank,
            nomor="OTHER-1",
            nama="Other member",
            no_hp="",
            email="other@example.invalid",
        )
        Pencairan.objects.create(
            bank_sampah=other_bank,
            nasabah=other_member,
            dicatat_oleh=fixture_user,
            nominal=1,
            metode=Pencairan.Metode.TUNAI,
            saldo_sebelum=1,
            saldo_sesudah=0,
        )

        with self.assertRaisesMessage(CommandError, "foreign financial or team records"):
            self.command("cleanup")
        self.assertTrue(User.objects.filter(pk=fixture_user.pk).exists())

    def test_cleanup_refuses_revision_referencing_fixture_user_from_other_bank(self) -> None:
        with TemporaryDirectory() as folder:
            self.command("seed", manifest=Path(folder) / "accounts.json")
        fixture_user = User.objects.get(pk=fixture_id("test-pil-393", "user", 0))
        other_bank = BankSampah.objects.create(nama="Other bank", no_hp_pic="")
        other_user = User.objects.create_user(
            email="other@example.invalid", nama="Other user", bank_sampah=other_bank
        )
        other_member = Nasabah.objects.create(
            bank_sampah=other_bank,
            nomor="OTHER-1",
            nama="Other member",
            no_hp="",
            email="other@example.invalid",
        )
        payout = Pencairan.objects.create(
            bank_sampah=other_bank,
            nasabah=other_member,
            dicatat_oleh=other_user,
            nominal=1,
            metode=Pencairan.Metode.TUNAI,
            saldo_sebelum=1,
            saldo_sesudah=0,
        )
        PencairanRevisi.objects.create(
            pencairan=payout,
            versi=1,
            tanggal=timezone.now(),
            nominal=1,
            metode=Pencairan.Metode.TUNAI,
            saldo_sebelum=1,
            saldo_sesudah=0,
            alasan="Fixture cleanup guard test",
            diubah_oleh=fixture_user,
        )

        with self.assertRaisesMessage(CommandError, "foreign financial or team records"):
            self.command("cleanup")
        self.assertTrue(User.objects.filter(pk=fixture_user.pk).exists())

    def test_cleanup_clears_fixture_payout_drafts_before_archiving(self) -> None:
        with TemporaryDirectory() as folder:
            self.command("seed", manifest=Path(folder) / "accounts.json")
        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        member = Nasabah.objects.filter(bank_sampah=bank).first()
        user = User.objects.get(pk=fixture_id("test-pil-393", "user", 0))
        assert member is not None
        draft = DraftPencairan.objects.create(bank_sampah=bank, dibuat_oleh=user, diubah_oleh=user)
        DraftPencairanItem.objects.create(draft=draft, nasabah=member, nominal=1)

        cleanup = self.command("cleanup")
        self.assertTrue(cleanup["cleaned"])
        self.assertFalse(DraftPencairan.objects.filter(bank_sampah=bank).exists())
        self.assertFalse(Nasabah.objects.filter(pk=member.pk).exists())
        self.assertFalse(User.objects.filter(pk=user.pk).exists())

    def test_cleanup_refuses_missing_owned_fixture(self) -> None:
        with self.assertRaisesMessage(CommandError, "Owned fixture bank not found"):
            self.command("cleanup")

    def test_cleanup_preserves_cross_boundary_lead_audit_and_rolls_back(self) -> None:
        run_id = "test-pil-393"
        with TemporaryDirectory() as folder:
            self.command("seed", profile="minimal", manifest=Path(folder) / "accounts.json")
        bank = BankSampah.objects.get(pk=fixture_id(run_id, "bank"))
        actor = User.objects.get(pk=fixture_id(run_id, "user", 0))
        target = User.objects.get(pk=fixture_id(run_id, "user", 1))
        foreign_bank = BankSampah.objects.create(nama="Foreign", no_hp_pic="")
        foreign_user = User.objects.create_user(email="foreign@example.test", nama="Foreign")
        valid = PengurusUtamaChangeLog.objects.create(
            bank_sampah=bank, actor=actor, target=target, action="promoted"
        )
        count_before = Transaksi.objects.filter(bank_sampah=bank).count()
        for audit_bank, audit_actor, audit_target in (
            (bank, foreign_user, target),
            (bank, actor, foreign_user),
            (foreign_bank, actor, foreign_user),
            (foreign_bank, foreign_user, target),
        ):
            with self.subTest(bank=audit_bank.pk, actor=audit_actor.pk, target=audit_target.pk):
                foreign = PengurusUtamaChangeLog.objects.create(
                    bank_sampah=audit_bank, actor=audit_actor, target=audit_target, action="demoted"
                )
                with self.assertRaisesMessage(CommandError, "Foreign lead audit"):
                    self.command("cleanup", profile="minimal")
                self.assertTrue(PengurusUtamaChangeLog.objects.filter(pk=valid.pk).exists())
                self.assertTrue(PengurusUtamaChangeLog.objects.filter(pk=foreign.pk).exists())
                self.assertEqual(Transaksi.objects.filter(bank_sampah=bank).count(), count_before)
                foreign.delete()
        self.command("cleanup", profile="minimal")
        self.assertFalse(PengurusUtamaChangeLog.objects.filter(pk=valid.pk).exists())

    def test_cleanup_refuses_unowned_schedule_in_fixture_bank(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            self.command("seed", manifest=manifest, profile="minimal")

        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        operator = User.objects.create_user("operator@example.com", nama="Operator")
        starts = timezone.now() + timedelta(days=2)
        schedule = JadwalKegiatan.objects.create(
            bank_sampah=bank,
            dibuat_oleh=operator,
            jenis_kegiatan=JadwalKegiatan.JenisKegiatan.PENCAIRAN,
            mulai_pada=starts,
            selesai_pada=starts + timedelta(hours=1),
            lokasi="Unowned schedule",
        )

        with self.assertRaisesMessage(CommandError, "Foreign data found in fixture bank"):
            self.command("cleanup")

        self.assertTrue(JadwalKegiatan.objects.filter(pk=schedule.pk).exists())
        bank.refresh_from_db()
        self.assertTrue(bank.is_active)

    def test_cleanup_refuses_unowned_waste_type_in_fixture_bank(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            self.command("seed", manifest=manifest, profile="minimal")

        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        waste_type = JenisSampah.objects.create(
            bank_sampah=bank,
            nomor="FOREIGN",
            nama_sampah="Unowned type",
        )

        with self.assertRaisesMessage(CommandError, "Foreign data found in fixture bank"):
            self.command("cleanup")

        waste_type.refresh_from_db()
        self.assertTrue(waste_type.is_active)
        bank.refresh_from_db()
        self.assertTrue(bank.is_active)

    def test_audit_refuses_fixture_bank_that_is_no_longer_induk(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            self.command("seed", manifest=manifest, profile="minimal")

        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        bank.jenis_organisasi = BankSampah.OrganizationType.MANDIRI
        bank.save(update_fields=["jenis_organisasi"])

        with self.assertRaisesMessage(CommandError, "active INDUK"):
            self.command("audit", profile="minimal")

    def test_audit_refuses_inactive_fixture_bank(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            self.command("seed", manifest=manifest, profile="minimal")

        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        bank.is_active = False
        bank.save(update_fields=["is_active"])

        with self.assertRaisesMessage(CommandError, "active INDUK"):
            self.command("audit", profile="minimal")

    def test_audit_refuses_pending_fixture_bank(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            self.command("seed", manifest=manifest, profile="minimal")

        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        bank.status = BankSampah.Status.PENDING
        bank.save(update_fields=["status"])

        with self.assertRaisesMessage(CommandError, "active INDUK"):
            self.command("audit", profile="minimal")

    def test_cleanup_refuses_foreign_data_in_owned_bank(self) -> None:
        with TemporaryDirectory() as folder:
            manifest = Path(folder) / "accounts.json"
            self.command("seed", manifest=manifest, profile="minimal")
        bank = BankSampah.objects.get(pk=fixture_id("test-pil-393", "bank"))
        User.objects.create_user("real@example.com", bank_sampah=bank, nama="Real UAT user")
        with self.assertRaisesMessage(CommandError, "Foreign data"):
            self.command("cleanup")
        self.assertTrue(User.objects.filter(email="real@example.com").exists())
