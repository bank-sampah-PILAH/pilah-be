import csv
import secrets
from collections import Counter
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from django.test import TestCase, override_settings

from api.management.commands.seed_uat_sprint4 import (
    PRODUCTION_CONFIRMATION,
    STAGING_CONFIRMATION,
    Command,
    create_credentials,
    read_credentials,
    uid,
)
from api.models import BankSampah, JadwalKegiatan, Nasabah, Pencairan, Saldo, Transaksi, User
from apps.authentication.services import AuthService


@override_settings(
    DEBUG=False,
    PILAH_ENVIRONMENT="staging",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class Sprint4SeedTests(TestCase):
    def setUp(self) -> None:
        self.password = secrets.token_urlsafe(24)
        env = patch.dict("os.environ", {"UAT_SHARED_PASSWORD": self.password})
        env.start()
        self.addCleanup(env.stop)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.credentials = Path(self.directory.name) / "credentials.txt"
        call_command(
            "seed_uat_sprint4",
            credentials_file=self.credentials,
            generate_credentials_only=True,
            stdout=StringIO(),
        )

    def seed(self, **kwargs: Any) -> None:
        call_command(
            "seed_uat_sprint4",
            credentials_file=self.credentials,
            environment="staging",
            confirm=STAGING_CONFIRMATION,
            stdout=StringIO(),
            **kwargs,
        )

    def test_group_conditions_and_password_login(self) -> None:
        self.seed()
        self.assertEqual(BankSampah.objects.count(), 8)
        self.assertEqual(User.objects.count(), 76)
        bank_a = BankSampah.objects.get(pk=uid("U", "bank", "A"))
        bank_b = BankSampah.objects.get(pk=uid("U", "bank", "B"))
        self.assertEqual(str(bank_a.latitude), "-6.368680")
        self.assertEqual(str(bank_a.longitude), "106.815870")
        self.assertEqual(str(bank_b.latitude), "-6.367680")
        self.assertEqual(str(bank_b.longitude), "106.816870")
        credentials = read_credentials(self.credentials)
        self.assertEqual(len(credentials), 76)
        for i in range(1, 11):
            r = User.objects.get(pk=uid("U", "user", f"R{i:02d}"))
            self.assertEqual(
                Counter(r.keanggotaan_nasabah.values_list("status", flat=True)),
                {"approved": 3, "pending": 2, "rejected": 1},
            )
            for bank in "AB":
                n = r.keanggotaan_nasabah.get(bank_sampah_id=uid("U", "bank", bank))
                self.assertTrue(Transaksi.objects.filter(nasabah=n).exists())
                self.assertTrue(Pencairan.objects.filter(nasabah=n).exists())
            j = User.objects.get(pk=uid("U", "user", f"J{i:02d}"))
            self.assertEqual(
                Counter(j.keanggotaan_nasabah.values_list("status", flat=True)),
                {"approved": 1, "pending": 3, "rejected": 1},
            )
            k = Nasabah.objects.get(user_id=uid("U", "user", f"K{i:02d}"))
            self.assertFalse(Transaksi.objects.filter(nasabah=k).exists())
            self.assertEqual(Saldo.objects.get(nasabah=k).total_saldo, 0)
            self.assertFalse(Nasabah.objects.filter(user_id=uid("U", "user", f"A{i:02d}")).exists())
            self.assertEqual(
                Nasabah.objects.get(user_id=uid("U", "user", f"W{i:02d}")).status, "pending"
            )
            self.assertEqual(
                Nasabah.objects.get(user_id=uid("U", "user", f"T{i:02d}")).status, "rejected"
            )
        first = (
            Transaksi.objects.filter(
                nasabah__user_id=uid("U", "user", "R01"), bank_sampah_id=uid("U", "bank", "A")
            )
            .order_by("tanggal")
            .first()
        )
        second = (
            Transaksi.objects.filter(
                nasabah__user_id=uid("U", "user", "R02"), bank_sampah_id=uid("U", "bank", "A")
            )
            .order_by("tanggal")
            .first()
        )
        assert first is not None
        assert second is not None
        self.assertNotEqual(first.tanggal.date(), second.tanggal.date())
        self.assertNotEqual(first.total_nilai, second.total_nilai)
        first_dates = {
            tx.tanggal.date()
            for tx in Transaksi.objects.filter(
                nasabah__user_id=uid("U", "user", "R01"), bank_sampah_id=uid("U", "bank", "A")
            )
        }
        second_dates = {
            tx.tanggal.date()
            for tx in Transaksi.objects.filter(
                nasabah__user_id=uid("U", "user", "R02"), bank_sampah_id=uid("U", "bank", "A")
            )
        }
        self.assertTrue(first_dates.isdisjoint(second_dates))
        self.assertEqual(
            JadwalKegiatan.objects.filter(
                bank_sampah_id=uid("U", "bank", "A"), status="diterbitkan"
            ).count(),
            2,
        )
        for code in ("R01", "P1", "P2", "M1"):
            self.assertTrue(
                AuthService.login_with_password(*credentials[f"U-{code}"])["access_token"]
            )

    def test_dry_run_and_safe_reseed(self) -> None:
        self.seed(dry_run=True)
        self.assertFalse(User.objects.exists())
        self.seed()
        user = User.objects.get(pk=uid("U", "user", "R01"))
        user.nama = "Changed by UAT"
        user.save(update_fields=["nama"])
        with self.assertRaisesMessage(CommandError, "A UAT fixture or email already exists"):
            self.seed()
        user.refresh_from_db()
        self.assertEqual(user.nama, "Changed by UAT")
        self.assertEqual(User.objects.count(), 76)

    def test_collision_rolls_back(self) -> None:
        email, _ = read_credentials(self.credentials)["U-R01"]
        User.objects.create_user(email=email, password="unrelated-secure-password", nama="Existing")
        with self.assertRaisesMessage(CommandError, "A UAT fixture or email already exists"):
            self.seed()
        self.assertEqual(User.objects.count(), 1)
        self.assertFalse(BankSampah.objects.exists())

    def test_case_insensitive_email_collision_rolls_back(self) -> None:
        email, _ = read_credentials(self.credentials)["U-R01"]
        existing = User.objects.create_user(
            email=email, password="unrelated-secure-password", nama="Existing"
        )
        User.objects.filter(pk=existing.pk).update(email=email.upper())
        with self.assertRaisesMessage(CommandError, "A UAT fixture or email already exists"):
            self.seed()
        self.assertEqual(User.objects.count(), 1)
        self.assertFalse(BankSampah.objects.exists())

    @override_settings(PILAH_ENVIRONMENT="production")
    def test_production_requires_explicit_target_and_confirmation(self) -> None:
        with self.assertRaisesMessage(CommandError, "Staging requires"):
            self.seed()
        options = {
            "credentials_file": self.credentials,
            "environment": "production",
            "stdout": StringIO(),
        }
        with self.assertRaisesMessage(CommandError, "Production requires"):
            call_command("seed_uat_sprint4", **options)
        call_command("seed_uat_sprint4", confirm=PRODUCTION_CONFIRMATION, dry_run=True, **options)
        self.assertFalse(User.objects.exists())
        self.assertFalse(BankSampah.objects.exists())
        call_command("seed_uat_sprint4", confirm=PRODUCTION_CONFIRMATION, **options)
        self.assertEqual(User.objects.count(), 76)
        self.assertEqual(BankSampah.objects.count(), 8)

    def test_production_confirmation_cannot_seed_staging(self) -> None:
        with self.assertRaisesMessage(CommandError, "Production requires"):
            Command._validate_environment("production", PRODUCTION_CONFIRMATION)

    def test_credentials_private_and_not_overwritten(self) -> None:
        self.assertEqual(self.credentials.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(CommandError):
            call_command(
                "seed_uat_sprint4",
                credentials_file=self.credentials,
                generate_credentials_only=True,
                stdout=StringIO(),
            )

    def test_environment_guards(self) -> None:
        with self.assertRaisesMessage(CommandError, "Staging requires"):
            Command._validate_environment("staging", "")
        with self.assertRaisesMessage(CommandError, "Local UAT fixtures require"):
            Command._validate_environment("local", "")
        with override_settings(DEBUG=True, PILAH_ENVIRONMENT="local"):
            with patch.dict(
                settings.DATABASES["default"], {"ENGINE": "django.db.backends.postgresql"}
            ):
                with self.assertRaisesMessage(CommandError, "Local UAT fixtures require"):
                    Command._validate_environment("local", "")
            with patch.dict(
                settings.DATABASES["default"], {"ENGINE": "django.db.backends.sqlite3"}
            ):
                Command._validate_environment("local", "")

    def test_invalid_credentials_are_rejected(self) -> None:
        original = self.credentials.read_text(encoding="utf-8")
        rows = list(csv.reader(original.splitlines(), delimiter="\t"))
        variants = (
            ("bad\theader\n", "TSV columns"),
            (original.replace(rows[1][0], "U-UNKNOWN", 1), "Credential codes"),
            (original.replace(rows[2][1], rows[1][1], 1), "distinct email"),
            ("\n".join(original.splitlines()[:-1]) + "\n", "exactly the 76"),
        )
        for contents, error in variants:
            with self.subTest(error=error):
                self.credentials.write_text(contents, encoding="utf-8")
                with self.assertRaisesMessage(CommandError, error):
                    read_credentials(self.credentials)
        self.credentials.write_text(original, encoding="utf-8")
        with patch(
            "api.management.commands.seed_uat_sprint4.validate_password",
            side_effect=ValidationError("invalid"),
        ):
            with self.assertRaisesMessage(CommandError, "does not meet the password policy"):
                read_credentials(self.credentials)
        self.credentials.chmod(0o644)
        with self.assertRaisesMessage(CommandError, "must be private"):
            read_credentials(self.credentials)
        with self.assertRaisesMessage(CommandError, "Cannot read credential file"):
            read_credentials(self.credentials.parent / "missing")

    def test_credential_generation_uses_shared_uat_password(self) -> None:
        path = self.credentials.parent / "shared.txt"
        create_credentials(path)
        with path.open(encoding="utf-8", newline="") as source:
            rows = list(csv.DictReader(source, delimiter="\t"))
        self.assertEqual(len(rows), 76)
        self.assertEqual({row["password"] for row in rows}, {self.password})

    def test_missing_shared_password_does_not_create_file(self) -> None:
        path = self.credentials.parent / "missing-secret.txt"
        with patch.dict("os.environ", {"UAT_SHARED_PASSWORD": ""}):
            with self.assertRaisesMessage(CommandError, "Set UAT_SHARED_PASSWORD"):
                create_credentials(path)
        self.assertFalse(path.exists())

    def test_invalid_tsv_password_does_not_create_file(self) -> None:
        path = self.credentials.parent / "invalid-format.txt"
        for password in (" leading", "trailing ", "in\tbetween", "in\nbetween"):
            with (
                self.subTest(password=password),
                patch.dict("os.environ", {"UAT_SHARED_PASSWORD": password}),
            ):
                with self.assertRaisesMessage(CommandError, "Set UAT_SHARED_PASSWORD"):
                    create_credentials(path)
                self.assertFalse(path.exists())

    def test_credential_generation_rejects_invalid_shared_password(self) -> None:
        path = self.credentials.parent / "invalid.txt"
        with patch(
            "api.management.commands.seed_uat_sprint4.validate_password",
            side_effect=ValidationError("invalid"),
        ):
            with self.assertRaisesMessage(CommandError, "does not meet the password policy"):
                create_credentials(path)

    def test_integrity_conflict_is_reported_and_rolled_back(self) -> None:
        def fail_after_write(*args: Any) -> None:
            User.objects.create_user(email="partial@example.test", password="test-password")
            raise IntegrityError("conflict")

        with patch.object(Command, "_seed_group", side_effect=fail_after_write):
            with self.assertRaisesMessage(CommandError, "Fixture conflict; no UAT data was saved"):
                self.seed()
        self.assertFalse(User.objects.exists())
