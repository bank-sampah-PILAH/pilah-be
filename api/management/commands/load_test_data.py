"""Run-owned load-test fixtures; production requires an explicit guarded opt-in."""

import json
import os
import re
import secrets
import stat
import tempfile
from argparse import ArgumentParser
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.models import Count, F, Q, QuerySet, Sum
from django.db.models.functions import Floor
from django.utils import timezone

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
    PengurusDikeluarkan,
    PengurusUtamaChangeLog,
    Saldo,
    Transaksi,
    TransaksiRevisi,
    User,
)
from apps.waste_catalog.services import catat_harga

CONFIRMATION = "PIL-393-STAGING-ONLY"
PRODUCTION_CONFIRMATION = "PIL-530-PRODUCTION-ONLY"
PRODUCTION_PROJECT = "pilah-app"
PRODUCTION_REGION = "asia-southeast2"
PRODUCTION_SERVICE = "pilah-be"
PRODUCTION_INSTANCE = f"{PRODUCTION_PROJECT}:{PRODUCTION_REGION}:pilah-postgres"
PRODUCTION_DATABASE = "pilah"
PRODUCTION_DB_USER = "pilah"
POSTGRESQL_ENGINE = "django.db.backends.postgresql"
FIXTURE_PROFILES = {"full": (1000, 10000), "minimal": (21, 1029)}
FIXTURE_ACCOUNT_COUNT = 30
FIXTURE_STAFF_COUNT = 21
PRICE = Decimal(2500)


def fixture_id(run_id: str, kind: str, number: int = 0) -> UUID:
    return uuid5(NAMESPACE_URL, f"pilah-load/PIL-393/{run_id}/{kind}/{number}")


def private_json(path: Path, data: dict[str, Any]) -> None:
    path = Command._private_manifest_path(path)
    # O_EXCL refuses existing files and symlinks at the credential manifest path.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
        json.dump(data, output, indent=2)


class Command(BaseCommand):
    help = "Prepare, reset, audit or clean up one isolated PIL-393 load-test bank."

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.profile = "full"
        self.customer_count, self.history_count = FIXTURE_PROFILES[self.profile]

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=("seed", "reset", "audit", "cleanup", "telemetry"))
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--confirm", required=True)
        parser.add_argument("--manifest", type=Path)
        parser.add_argument("--profile", choices=tuple(FIXTURE_PROFILES), default="full")
        parser.add_argument("--production-instance")
        parser.add_argument("--expected-writes", type=int)
        parser.add_argument("--expected-drafts", type=int)
        parser.add_argument("--expected-payouts", type=int)

    def handle(self, *args: Any, **options: Any) -> None:
        run_id = options["run_id"]
        action = options["action"]
        manifest_path = options["manifest"]
        self.profile = options.get("profile", "full")
        self._validate_request(run_id, action, manifest_path, options)
        self.customer_count, self.history_count = FIXTURE_PROFILES[self.profile]
        with transaction.atomic():
            result = self._run_action(run_id, action, manifest_path, options)
        self.stdout.write(json.dumps(result))

    @staticmethod
    def _validate_request(
        run_id: str, action: str, manifest_path: Path | None, options: dict[str, Any]
    ) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", run_id):
            raise CommandError("run-id must be 1–32 lowercase letters, digits or hyphens")
        profile = options.get("profile", "full")
        if profile not in FIXTURE_PROFILES:
            raise CommandError("Unknown fixture profile")
        database = settings.DATABASES["default"]
        if settings.PILAH_ENVIRONMENT == "production":
            Command._validate_production_target(database, profile, options)
        else:
            if options["confirm"] != CONFIRMATION:
                raise CommandError(f"Pass --confirm={CONFIRMATION}")
            Command._validate_nonproduction_target(database)

        if action == "seed":
            Command._validate_seed_manifest(manifest_path)

    @staticmethod
    def _validate_production_target(
        database: dict[str, Any], profile: str, options: dict[str, Any]
    ) -> None:
        if (
            options["confirm"] != PRODUCTION_CONFIRMATION
            or profile != "minimal"
            or options.get("production_instance") != PRODUCTION_INSTANCE
            or settings.DEBUG
            or database.get("ENGINE") != POSTGRESQL_ENGINE
            or database.get("NAME") != PRODUCTION_DATABASE
            or database.get("USER") != PRODUCTION_DB_USER
            or not Command._is_allowlisted_production_socket(database.get("HOST"))
        ):
            raise CommandError(
                "Production fixture access requires the exact PIL-530 opt-in, "
                "Cloud SQL instance, database, user, socket and minimal profile"
            )

    @staticmethod
    def _is_allowlisted_production_socket(host: Any) -> bool:
        socket_root_value = os.getenv("PILAH_LOAD_TEST_SOCKET_ROOT", "")
        try:
            socket_root = Path(socket_root_value)
            resolved_root = socket_root.resolve(strict=True)
            root_stat = resolved_root.stat()
            temp_root = Path(tempfile.gettempdir()).resolve(strict=True)
        except (OSError, RuntimeError):
            return False
        socket_host = str(resolved_root / PRODUCTION_INSTANCE)
        return (
            socket_root == resolved_root
            and resolved_root.parent == temp_root
            and resolved_root.name.startswith("pil530-cloud-sql-")
            and stat.S_ISDIR(root_stat.st_mode)
            and stat.S_IMODE(root_stat.st_mode) == 0o700
            and root_stat.st_uid == os.getuid()
            and host == socket_host
            and os.getenv("PILAH_LOAD_TEST_DB_HOST") == socket_host
            and os.getenv("PILAH_LOAD_TEST_DB_INSTANCE") == PRODUCTION_INSTANCE
        )

    @staticmethod
    def _validate_nonproduction_target(database: dict[str, Any]) -> None:
        engine = database.get("ENGINE")
        host = database.get("HOST", "")
        staging_db_host = getattr(
            settings, "PILAH_STAGING_DB_HOST", os.getenv("PILAH_STAGING_DB_HOST", "")
        )
        local = (
            settings.DEBUG
            and settings.PILAH_ENVIRONMENT in ("", "local")
            and (
                (
                    engine == "django.db.backends.sqlite3"
                    and host in ("", "localhost", "127.0.0.1", "::1")
                )
                or (
                    engine == POSTGRESQL_ENGINE
                    and isinstance(host, str)
                    and host.lower() in ("localhost", "127.0.0.1", "::1", "db")
                )
            )
        )
        staging = (
            settings.PILAH_ENVIRONMENT == "staging"
            and engine == POSTGRESQL_ENGINE
            and isinstance(host, str)
            and host.lower().endswith(".neon.tech")
            and isinstance(staging_db_host, str)
            and host.lower() == staging_db_host.lower()
        )
        if not (local or staging):
            raise CommandError("Only a local database or staging's separate Neon DB is allowed")

    @staticmethod
    def _validate_seed_manifest(manifest_path: Path | None) -> None:
        if manifest_path is None or not manifest_path.is_absolute() or manifest_path.exists():
            raise CommandError("seed requires a new absolute --manifest path outside Git")
        safe_path = Command._private_manifest_path(manifest_path)
        if any((parent / ".git").exists() for parent in safe_path.parents):
            raise CommandError("seed manifest must be outside Git worktrees")

    @staticmethod
    def _private_manifest_path(path: Path) -> Path:
        try:
            parent = path.parent.resolve(strict=True)
            parent_stat = parent.stat()
        except (OSError, RuntimeError):
            raise CommandError("seed manifest must be inside a private directory") from None
        if (
            not stat.S_ISDIR(parent_stat.st_mode)
            or parent_stat.st_uid != os.getuid()
            or parent_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            raise CommandError("seed manifest must be inside a private directory")
        return parent / path.name

    def _run_action(
        self, run_id: str, action: str, manifest_path: Path | None, options: dict[str, Any]
    ) -> dict[str, Any]:
        bank_id = fixture_id(run_id, "bank")
        if action == "seed":
            if BankSampah.objects.filter(pk=bank_id).exists():
                raise CommandError("Fixture already exists; use reset to retain sessions")
            manifest = self.seed(run_id)
            assert manifest_path is not None
            # Failure to persist credentials rolls back all fixture writes.
            result = self.audit(run_id, 0)
            private_json(manifest_path, manifest)
            return result

        if action == "reset" and BankSampah.objects.filter(pk=bank_id, is_active=False).exists():
            raise CommandError("Fixture bank is archived; refusing reset")
        self.check_owner(run_id)
        if action == "telemetry":
            return self.telemetry()
        if action == "audit":
            return self.audit(
                run_id,
                options["expected_writes"],
                options["expected_drafts"],
                options["expected_payouts"],
            )
        if action == "cleanup":
            self._guard_payouts_and_drafts(run_id, bank_id, action)
            self.reset_activity(run_id, bank_id)
            self._cleanup_primary_logs(run_id, bank_id)
        if action == "reset":
            if not BankSampah.objects.filter(pk=bank_id, is_active=True).exists():
                raise CommandError("Fixture bank is archived; refusing reset")
            self.reset_activity(run_id, bank_id)
            self.history(run_id)
            self.restore_team(run_id, bank_id)
            return self.audit(run_id, 0, 0, 0)
        Transaksi.objects.filter(bank_sampah_id=bank_id).delete()
        JadwalKegiatan.objects.filter(
            bank_sampah_id=bank_id, pk=fixture_id(run_id, "jadwal")
        ).delete()
        Nasabah.objects.filter(bank_sampah_id=bank_id).delete()
        user_model = self._user_model_for_applied_schema()
        user_model.objects.filter(pk__in=self.user_ids(run_id)).delete()
        # Price versions are append-only and PROTECT their fixture bank/type.
        # Keep those rows with explicitly inactive archival parents.
        JenisSampah.objects.filter(bank_sampah_id=bank_id, pk=fixture_id(run_id, "jenis")).update(
            is_active=False
        )
        BankSampah.objects.filter(pk=bank_id).update(is_active=False)
        retained_prices = HargaSampah.objects.filter(bank_sampah_id=bank_id).count()
        return {
            "run_id": run_id,
            "cleaned": True,
            "retained_immutable_prices": retained_prices,
            "archived_bank_id": str(bank_id),
        }

    def _guard_payouts_and_drafts(self, run_id: str, bank_id: UUID, action: str) -> None:
        if action != "cleanup":
            return
        user_ids = self.user_ids(run_id)
        foreign_payouts = Pencairan.objects.filter(
            Q(nasabah__bank_sampah_id=bank_id) | Q(dicatat_oleh_id__in=user_ids)
        ).exclude(bank_sampah_id=bank_id)
        foreign_revisions = PencairanRevisi.objects.filter(diubah_oleh_id__in=user_ids).exclude(
            pencairan__bank_sampah_id=bank_id
        )
        foreign_drafts = DraftPencairan.objects.filter(
            Q(dibuat_oleh_id__in=user_ids) | Q(diubah_oleh_id__in=user_ids)
        ).exclude(bank_sampah_id=bank_id)
        foreign_transactions = TransaksiRevisi.objects.filter(diubah_oleh_id__in=user_ids).exclude(
            transaksi__bank_sampah_id=bank_id
        )
        foreign_team_logs = PengurusDikeluarkan.objects.filter(
            Q(user_id__in=user_ids) | Q(dikeluarkan_oleh_id__in=user_ids)
        ).exclude(bank_sampah_id=bank_id)
        foreign_draft_items = DraftPencairanItem.objects.filter(
            nasabah__bank_sampah_id=bank_id
        ).exclude(draft__bank_sampah_id=bank_id)
        if any(
            query.exists()
            for query in (
                foreign_payouts,
                foreign_revisions,
                foreign_drafts,
                foreign_transactions,
                foreign_team_logs,
                foreign_draft_items,
            )
        ):
            raise CommandError(
                "Fixture bank has foreign financial or team records; refusing cleanup"
            )

    @staticmethod
    def user_ids(run_id: str) -> list[UUID]:
        return [fixture_id(run_id, "user", index) for index in range(FIXTURE_ACCOUNT_COUNT)]

    def check_owner(self, run_id: str) -> None:
        bank_id = fixture_id(run_id, "bank")
        bank = BankSampah.objects.filter(pk=bank_id, nama=f"PIL-393 LOAD {run_id}").first()
        if not bank:
            raise CommandError("Owned fixture bank not found")
        if (
            not bank.is_active
            or bank.status != BankSampah.Status.ACTIVE
            or bank.jenis_organisasi != BankSampah.OrganizationType.INDUK
        ):
            raise CommandError("Fixture bank must remain active INDUK; refusing changes")
        users = User.objects.filter(bank_sampah_id=bank_id)
        fixture_users = User.objects.filter(pk__in=self.user_ids(run_id))
        members = Nasabah.objects.filter(bank_sampah_id=bank_id)
        if (
            Transaksi.objects.filter(bank_sampah_id=bank_id)
            .exclude(dicatat_oleh_id__in=self.user_ids(run_id))
            .exists()
            or users.exclude(pk__in=self.user_ids(run_id)).exists()
            or fixture_users.count() != FIXTURE_ACCOUNT_COUNT
            or fixture_users.exclude(bank_sampah__isnull=True)
            .exclude(bank_sampah_id=bank_id)
            .exists()
            or users.filter(is_staff=True).exists()
            or users.filter(is_superuser=True).exists()
            or users.exclude(email__endswith=f"@{run_id}.load.invalid").exists()
            or members.exclude(
                pk__in=[
                    fixture_id(run_id, "nasabah", index) for index in range(self.customer_count)
                ]
            ).exists()
            or JadwalKegiatan.objects.filter(bank_sampah_id=bank_id).count() != 1
            or not JadwalKegiatan.objects.filter(
                bank_sampah_id=bank_id, pk=fixture_id(run_id, "jadwal")
            ).exists()
            or JenisSampah.objects.filter(bank_sampah_id=bank_id).count() != 1
            or not JenisSampah.objects.filter(
                bank_sampah_id=bank_id, pk=fixture_id(run_id, "jenis")
            ).exists()
        ):
            raise CommandError("Foreign data found in fixture bank; refusing changes")

    @staticmethod
    def _user_model_for_applied_schema() -> type[Any]:
        """Use the database's applied user schema, which may lag this branch."""
        loader = MigrationLoader(connection)
        if not loader.applied_migrations:
            raise CommandError("Database has no applied migrations; refusing fixture")
        try:
            state = loader.project_state(nodes=list(loader.applied_migrations))
            schema_user = state.apps.get_model(User._meta.app_label, User.__name__)
        except LookupError as error:
            raise CommandError("Applied migrations do not define the user model") from error

        with connection.cursor() as cursor:
            description = connection.introspection.get_table_description(
                cursor, schema_user._meta.db_table
            )
        actual_columns = {column.name for column in description}
        schema_columns = {field.column for field in schema_user._meta.local_concrete_fields}
        if actual_columns != schema_columns:
            raise CommandError(
                "User table does not match its applied migration state; refusing fixture"
            )

        current_columns = {field.column for field in User._meta.local_concrete_fields}
        has_primary_log = (
            "api",
            "0047_pengurusutamachangelog_and_more",
        ) in loader.applied_migrations
        return User if actual_columns == current_columns and has_primary_log else schema_user

    def _cleanup_primary_logs(self, run_id: str, bank_id: UUID) -> None:
        """Delete only this run's synthetic audit records, refusing cross-run references."""
        if ("api", "0047_pengurusutamachangelog_and_more") not in MigrationLoader(
            connection
        ).applied_migrations:
            return
        user_ids = self.user_ids(run_id)
        in_bank = PengurusUtamaChangeLog.objects.filter(bank_sampah_id=bank_id)
        foreign_in_bank = in_bank.exclude(actor_id__in=user_ids, target_id__in=user_ids).exists()
        fixture_users_elsewhere = (
            PengurusUtamaChangeLog.objects.filter(
                Q(actor_id__in=user_ids) | Q(target_id__in=user_ids)
            )
            .exclude(bank_sampah_id=bank_id)
            .exists()
        )
        if foreign_in_bank or fixture_users_elsewhere:
            raise CommandError("Foreign lead audit found in fixture; refusing cleanup")
        in_bank.filter(actor_id__in=user_ids, target_id__in=user_ids).delete()

    def seed(self, run_id: str) -> dict[str, Any]:
        user_model = self._user_model_for_applied_schema()
        user_fields = {field.name for field in user_model._meta.local_concrete_fields}
        bank = BankSampah.objects.create(
            id=fixture_id(run_id, "bank"),
            nama=f"PIL-393 LOAD {run_id}",
            no_hp_pic="",
            alamat="Synthetic load-test data only",
            jenis_organisasi=BankSampah.OrganizationType.INDUK,
        )
        password = secrets.token_urlsafe(24)
        password_hash = make_password(password)
        accounts = []
        users = []
        for index in range(FIXTURE_ACCOUNT_COUNT):
            role = User.Role.PENGELOLA if index < FIXTURE_STAFF_COUNT else User.Role.NASABAH
            email = f"user-{index:02d}@{run_id}.load.invalid"
            user_data: dict[str, Any] = {
                "id": fixture_id(run_id, "user", index),
                "email": email,
                "nama": f"Load User {index:02d}",
                "role": role,
                "bank_sampah_id": bank.pk,
                "password": password_hash,
                "email_verified": True,
                "is_profile_complete": True,
                "is_primary_pengelola": index == 0,
            }
            if "roles" in user_fields:
                user_data["roles"] = [role]
            user = user_model(**user_data)
            users.append(user)
            accounts.append(
                {
                    "id": str(user.id),
                    "email": email,
                    "password": password,
                    "role": role,
                    "nasabah_id": str(fixture_id(run_id, "nasabah", index - FIXTURE_STAFF_COUNT))
                    if index >= FIXTURE_STAFF_COUNT
                    else None,
                }
            )
        if user_model is User:
            User.objects.bulk_create(users)
        else:
            QuerySet(model=user_model, using=connection.alias).bulk_create(users, batch_size=500)
        members = [
            Nasabah(
                id=fixture_id(run_id, "nasabah", index),
                bank_sampah=bank,
                user_id=users[index + FIXTURE_STAFF_COUNT].pk
                if index < FIXTURE_ACCOUNT_COUNT - FIXTURE_STAFF_COUNT
                else None,
                nomor=f"LOAD{index:04d}",
                nama=f"Load Nasabah {index:04d}",
                no_hp=f"LOAD-{run_id[:8]}-{index:04d}",
                email=users[index + FIXTURE_STAFF_COUNT].email
                if index < FIXTURE_ACCOUNT_COUNT - FIXTURE_STAFF_COUNT
                else f"member-{index}@{run_id}.load.invalid",
                alamat="Synthetic test address",
            )
            for index in range(self.customer_count)
        ]
        Nasabah.objects.bulk_create(members)
        Saldo.objects.bulk_create([Saldo(nasabah=member) for member in members])
        jenis = JenisSampah.objects.create(
            id=fixture_id(run_id, "jenis"),
            bank_sampah=bank,
            nomor="LOAD01",
            nama_sampah="Load Plastik",
        )
        catat_harga(jenis, PRICE, timezone.now(), User(id=users[0].pk))
        start = timezone.now() + timedelta(days=1)
        JadwalKegiatan.objects.create(
            id=fixture_id(run_id, "jadwal"),
            bank_sampah=bank,
            dibuat_oleh_id=users[0].pk,
            jenis_kegiatan=JadwalKegiatan.JenisKegiatan.PENIMBANGAN,
            mulai_pada=start,
            selesai_pada=start + timedelta(hours=2),
            lokasi="Synthetic load-test location",
            status=JadwalKegiatan.Status.DITERBITKAN,
        )
        self.history(run_id)
        return {
            "run_id": run_id,
            "bank_id": str(bank.id),
            "jenis_id": str(jenis.id),
            "price": int(PRICE),
            "fixture_profile": self.profile,
            "customers": self.customer_count,
            "history": self.history_count,
            "recipient_ids": [str(member.id) for member in members],
            "staff_ids": [account["id"] for account in accounts if account["role"] == "pengelola"],
            "edit_transaction_ids": [
                str(fixture_id(run_id, "history", i)) for i in range(FIXTURE_STAFF_COUNT)
            ],
            "void_transaction_ids": [
                str(fixture_id(run_id, "history", 1000 + i)) for i in range(FIXTURE_STAFF_COUNT)
            ],
            "accounts": accounts,
        }

    def reset_activity(self, run_id: str, bank_id: UUID) -> None:
        user_ids = self.user_ids(run_id)
        bank_payouts = Pencairan.objects.filter(bank_sampah_id=bank_id)
        if (
            bank_payouts.exclude(dicatat_oleh_id__in=user_ids).exists()
            or bank_payouts.exclude(nasabah__bank_sampah_id=bank_id).exists()
            or Pencairan.objects.filter(
                Q(nasabah__bank_sampah_id=bank_id) | Q(dicatat_oleh_id__in=user_ids)
            )
            .exclude(bank_sampah_id=bank_id)
            .exists()
        ):
            raise CommandError("Foreign payout found in fixture bank; refusing reset")
        drafts = DraftPencairan.objects.filter(bank_sampah_id=bank_id)
        if (
            drafts.exclude(dibuat_oleh_id__in=user_ids, diubah_oleh_id__in=user_ids).exists()
            or DraftPencairanItem.objects.filter(draft__bank_sampah_id=bank_id)
            .exclude(nasabah__bank_sampah_id=bank_id)
            .exists()
            or DraftPencairan.objects.filter(
                Q(dibuat_oleh_id__in=user_ids) | Q(diubah_oleh_id__in=user_ids)
            )
            .exclude(bank_sampah_id=bank_id)
            .exists()
        ):
            raise CommandError("Foreign payout draft found in fixture bank; refusing reset")
        if (
            TransaksiRevisi.objects.filter(transaksi__bank_sampah_id=bank_id)
            .exclude(diubah_oleh_id__in=user_ids)
            .exists()
        ):
            raise CommandError("Foreign setoran revision found in fixture bank; refusing reset")
        if (
            PencairanRevisi.objects.filter(pencairan__bank_sampah_id=bank_id)
            .exclude(diubah_oleh_id__in=user_ids)
            .exists()
            or PengurusDikeluarkan.objects.filter(bank_sampah_id=bank_id)
            .exclude(dikeluarkan_oleh_id__in=user_ids)
            .exists()
        ):
            raise CommandError("Foreign payout/team revision found in fixture bank; refusing reset")
        PencairanRevisi.objects.filter(pencairan__bank_sampah_id=bank_id).delete()
        bank_payouts.delete()
        drafts.delete()
        TransaksiRevisi.objects.filter(transaksi__bank_sampah_id=bank_id).delete()
        PengurusDikeluarkan.objects.filter(bank_sampah_id=bank_id).delete()

    def restore_team(self, run_id: str, bank_id: UUID) -> None:
        staff_ids = [fixture_id(run_id, "user", index) for index in range(FIXTURE_STAFF_COUNT)]
        staff = User.objects.filter(pk__in=staff_ids, role=User.Role.PENGELOLA, is_active=True)
        if staff.count() != len(staff_ids):
            raise CommandError("Fixture team changed unexpectedly; refusing reset")
        staff.update(bank_sampah_id=bank_id, is_primary_pengelola=False)
        User.objects.filter(pk=staff_ids[0]).update(is_primary_pengelola=True)
        BankSampah.objects.filter(pk=bank_id).update(invite_token="")

    def history(self, run_id: str) -> None:
        bank_id = fixture_id(run_id, "bank")
        TransaksiRevisi.objects.filter(transaksi__bank_sampah_id=bank_id).delete()
        Transaksi.objects.filter(bank_sampah_id=bank_id).delete()
        now = timezone.now()
        transactions = [
            Transaksi(
                id=fixture_id(run_id, "history", index),
                bank_sampah_id=bank_id,
                nasabah_id=fixture_id(run_id, "nasabah", index % self.customer_count),
                dicatat_oleh_id=fixture_id(run_id, "user", index % FIXTURE_STAFF_COUNT),
                tanggal=now - timedelta(days=1 + index % 365),
                total_nilai=PRICE,
                catatan=f"PIL-393 baseline {run_id}",
            )
            for index in range(self.history_count)
        ]
        Transaksi.objects.bulk_create(transactions, batch_size=500)
        DetailTransaksi.objects.bulk_create(
            [
                DetailTransaksi(
                    transaksi=row,
                    jenis_sampah_id=fixture_id(run_id, "jenis"),
                    nama_sampah_snapshot="Load Plastik",
                    kategori_snapshot="plastik",
                    harga_snapshot=PRICE,
                    berat=Decimal(1),
                    subtotal=PRICE,
                )
                for row in transactions
            ],
            batch_size=500,
        )
        Saldo.objects.filter(nasabah__bank_sampah_id=bank_id).update(
            total_saldo=PRICE * (self.history_count // self.customer_count)
        )

    def audit(
        self,
        run_id: str,
        expected_writes: int | None,
        expected_drafts: int | None = None,
        expected_payouts: int | None = None,
    ) -> dict[str, Any]:
        bank_id = fixture_id(run_id, "bank")
        rows = Transaksi.objects.filter(bank_sampah_id=bank_id)
        members = Nasabah.objects.filter(bank_sampah_id=bank_id)
        draft_rows = DraftPencairan.objects.filter(bank_sampah_id=bank_id)
        payout_rows = Pencairan.objects.filter(bank_sampah_id=bank_id)
        writes, drafts, payouts = (
            rows.count() - self.history_count,
            draft_rows.count(),
            payout_rows.count(),
        )
        errors: list[str] = []
        self._audit_counts(
            errors,
            bank_id,
            members.count(),
            self.customer_count,
            writes,
            drafts,
            payouts,
            expected_writes,
            expected_drafts,
            expected_payouts,
        )
        self._audit_integrity(errors, run_id, bank_id, rows, payout_rows)
        self._audit_balances(errors, bank_id, members, rows, payout_rows)
        if errors:
            raise CommandError("Integrity failure: " + "; ".join(errors))
        return {
            "run_id": run_id,
            "customers": members.count(),
            "history": self.history_count,
            "fixture_profile": self.profile,
            "new_writes": writes,
            "payout_drafts": drafts,
            "payouts": payouts,
            "integrity_errors": 0,
        }

    def _audit_counts(
        self,
        errors: list[str],
        bank_id: UUID,
        member_count: int,
        expected_member_count: int,
        writes: int,
        drafts: int,
        payouts: int,
        expected_writes: int | None,
        expected_drafts: int | None,
        expected_payouts: int | None,
    ) -> None:
        if expected_writes is not None and writes != expected_writes:
            errors.append(f"Expected {expected_writes} new writes, found {writes}")
        if expected_drafts is not None and drafts != expected_drafts:
            errors.append(f"Expected {expected_drafts} payout drafts, found {drafts}")
        if expected_payouts is not None and payouts != expected_payouts:
            errors.append(f"Expected {expected_payouts} payouts, found {payouts}")
        if (
            member_count != expected_member_count
            or User.objects.filter(bank_sampah_id=bank_id).count() != FIXTURE_ACCOUNT_COUNT
        ):
            errors.append("Fixture account/customer count changed")

    @staticmethod
    def _audit_integrity(
        errors: list[str], run_id: str, bank_id: UUID, rows: Any, payout_rows: Any
    ) -> None:
        if (
            rows.annotate(items_total=Sum("items__subtotal"))
            .exclude(items_total=F("total_nilai"))
            .exists()
            or rows.filter(items__isnull=True).exists()
        ):
            errors.append("Transaction and item totals differ")
        if (
            DetailTransaksi.objects.filter(transaksi__bank_sampah_id=bank_id)
            .exclude(subtotal=Floor(F("berat") * F("harga_snapshot")))
            .exists()
        ):
            errors.append("Item amount differs from fixture price and weight")
        if rows.exclude(nasabah__bank_sampah_id=bank_id).exists():
            errors.append("Cross-bank recipient found")
        if (
            payout_rows.exclude(nasabah__bank_sampah_id=bank_id).exists()
            or DraftPencairanItem.objects.filter(draft__bank_sampah_id=bank_id)
            .exclude(nasabah__bank_sampah_id=bank_id)
            .exists()
        ):
            errors.append("Cross-bank payout recipient found")
        # Edits preserve a legacy setoran's missing key; that does not make it a new write.
        if (
            rows.exclude(catatan=f"PIL-393 baseline {run_id}")
            .filter(idempotency_key__isnull=True)
            .exclude(revisi__isnull=False)
            .exists()
        ):
            errors.append("A new write lacks an idempotency key")
        if (
            rows.exclude(idempotency_key=None)
            .values("idempotency_key")
            .annotate(n=Count("id"))
            .filter(n__gt=1)
            .exists()
        ):
            errors.append("Duplicate idempotency key")

    @staticmethod
    def _audit_balances(
        errors: list[str], bank_id: UUID, members: Any, rows: Any, payout_rows: Any
    ) -> None:
        deposit_totals = dict(
            rows.filter(status=Transaksi.Status.TERCATAT)
            .values("nasabah_id")
            .annotate(total=Sum("total_nilai"))
            .values_list("nasabah_id", "total")
        )
        payout_totals = dict(
            payout_rows.values("nasabah_id")
            .annotate(total=Sum("nominal"))
            .values_list("nasabah_id", "total")
        )
        balances = dict(
            Saldo.objects.filter(nasabah__bank_sampah_id=bank_id).values_list(
                "nasabah_id", "total_saldo"
            )
        )
        for member_id in members.values_list("pk", flat=True):
            expected = deposit_totals.get(member_id, Decimal(0)) - payout_totals.get(
                member_id, Decimal(0)
            )
            if balances.get(member_id, Decimal(0)) != expected:
                errors.append(f"Incorrect balance for {member_id}")

    @staticmethod
    def telemetry() -> dict[str, Any]:
        if connection.vendor != "postgresql":
            return {"database_metrics": "unavailable for non-PostgreSQL database"}
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*), count(*) FILTER (WHERE state = 'active'), "
                "count(*) FILTER (WHERE wait_event_type = 'Lock') "
                "FROM pg_stat_activity WHERE datname = current_database()"
            )
            connections, active, waiting = cursor.fetchone()
        return {"connections": connections, "active": active, "waiting_for_lock": waiting}
