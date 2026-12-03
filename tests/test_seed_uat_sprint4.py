from collections import Counter
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from api.management.commands.seed_uat_sprint4 import read_credentials, uid
from api.models import BankSampah, JadwalKegiatan, Nasabah, Pencairan, Saldo, Transaksi, User
from apps.authentication.services import AuthService


@override_settings(
    DEBUG=True,
    PILAH_ENVIRONMENT="local",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class Sprint4SeedTests(TestCase):
    def setUp(self) -> None:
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
            "seed_uat_sprint4", credentials_file=self.credentials, stdout=StringIO(), **kwargs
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
        assert first is not None and second is not None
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
        with self.assertRaises(CommandError):
            self.seed()
        user.refresh_from_db()
        self.assertEqual(user.nama, "Changed by UAT")
        self.assertEqual(User.objects.count(), 76)

    def test_collision_rolls_back(self) -> None:
        email, _ = read_credentials(self.credentials)["U-R01"]
        User.objects.create_user(email=email, password="unrelated-secure-password", nama="Existing")
        with self.assertRaises(CommandError):
            self.seed()
        self.assertEqual(User.objects.count(), 1)
        self.assertFalse(BankSampah.objects.exists())

    def test_case_insensitive_email_collision_rolls_back(self) -> None:
        email, _ = read_credentials(self.credentials)["U-R01"]
        existing = User.objects.create_user(
            email=email, password="unrelated-secure-password", nama="Existing"
        )
        User.objects.filter(pk=existing.pk).update(email=email.upper())
        with self.assertRaises(CommandError):
            self.seed()
        self.assertEqual(User.objects.count(), 1)
        self.assertFalse(BankSampah.objects.exists())

    @override_settings(PILAH_ENVIRONMENT="production")
    def test_never_seeds_production(self) -> None:
        with self.assertRaises(CommandError):
            self.seed()
        self.assertFalse(User.objects.exists())

    def test_credentials_private_and_not_overwritten(self) -> None:
        self.assertEqual(self.credentials.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(CommandError):
            call_command(
                "seed_uat_sprint4",
                credentials_file=self.credentials,
                generate_credentials_only=True,
                stdout=StringIO(),
            )
