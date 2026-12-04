"""Prepare the main Sprint 4 UAT dataset without touching existing rows.

Passwords live exclusively in the operator-supplied TSV file. Google accounts
and an isolated single-bank environment are external prerequisites.
"""

import csv
import os
import secrets
from argparse import ArgumentParser
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.utils import timezone

from api.models import (
    BankSampah,
    DetailTransaksi,
    JadwalKegiatan,
    JenisSampah,
    Nasabah,
    NasabahApprovalLog,
    Pencairan,
    Saldo,
    Transaksi,
    User,
)
from apps.waste_catalog.services import catat_harga

NAMESPACE = UUID("1f144acf-ce6f-4708-8ba5-0e45d3a2c9c3")
STAGING_CONFIRMATION = "SEED-UAT-SPRINT-4-STAGING"
PRODUCTION_CONFIRMATION = "SEED-UAT-SPRINT-4-PRODUCTION"
SETS = ("U",)
CODES = tuple(
    [f"{kind}{i:02d}" for kind in ("R", "K", "A", "W", "T", "J") for i in range(1, 11)]
    + [f"P{i}" for i in range(1, 7)]
    + [f"S{i}" for i in range(1, 7)]
    + [f"M{i}" for i in range(1, 5)]
)
HEADERS = ("kode", "email", "password")


def uid(*parts: str) -> UUID:
    return uuid5(NAMESPACE, "/".join(parts))


def shared_uat_password() -> str:
    """Read the operator-supplied password without providing a public default."""
    password = os.environ.get("UAT_SHARED_PASSWORD", "")
    if not password or password != password.strip() or any(c in password for c in "\t\r\n"):
        raise CommandError(
            "Set UAT_SHARED_PASSWORD to a nonempty password without surrounding "
            "whitespace or control characters."
        )
    try:
        validate_password(password)
    except ValidationError as exc:
        raise CommandError("UAT password does not meet the password policy.") from exc
    return password


def create_credentials(path: Path) -> None:
    """Write once with owner-only permissions; never replace existing secrets."""
    password = shared_uat_password()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output, delimiter="\t", lineterminator="\n")
            writer.writerow(HEADERS)
            for group in SETS:
                for code in CODES:
                    email = f"{code.lower()}@example.test"
                    writer.writerow((f"{group}-{code}", email, password))
    except OSError as exc:
        raise CommandError(f"Unable to create credential file: {exc.strerror}") from exc


def read_credentials(path: Path) -> dict[str, tuple[str, str]]:
    try:
        if path.stat().st_mode & 0o077:
            raise CommandError("Credential file must be private (chmod 600).")
        with path.open(encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source, delimiter="\t")
            if tuple(reader.fieldnames or ()) != HEADERS:
                raise CommandError(
                    "Credential file must have kode, email and password TSV columns."
                )
            rows = list(reader)
    except OSError as exc:
        raise CommandError(f"Cannot read credential file: {exc.strerror}") from exc
    expected = {f"{group}-{code}" for group in SETS for code in CODES}
    credentials: dict[str, tuple[str, str]] = {}
    emails: set[str] = set()
    for row in rows:
        code, email, password = (str(row.get(key) or "").strip() for key in HEADERS)
        email = email.lower()
        if code not in expected or code in credentials or not email.endswith("@example.test"):
            raise CommandError("Credential codes must be unique and use the example.test domain.")
        if email in emails:
            raise CommandError("Each UAT account needs a distinct email address.")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError(f"Password for {code} does not meet the password policy.") from exc
        credentials[code] = (email, password)
        emails.add(email)
    if set(credentials) != expected:
        raise CommandError("Credential file must contain exactly the 76 UAT account codes.")
    return credentials


class Command(BaseCommand):
    help = "Create the main Sprint 4 UAT fixtures, without resetting existing data."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--credentials-file", type=Path, required=True)
        parser.add_argument("--generate-credentials-only", action="store_true")
        parser.add_argument(
            "--environment", choices=("local", "staging", "production"), default="local"
        )
        parser.add_argument("--confirm", default="")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        path = options["credentials_file"]
        if options["generate_credentials_only"]:
            create_credentials(path)
            self.stdout.write("Private credentials file created; no database changes made.")
            return
        self._validate_environment(options["environment"], options["confirm"])
        credentials = read_credentials(path)
        try:
            with transaction.atomic():
                self._guard_existing(credentials)
                for group in SETS:
                    self._seed_group(group, credentials)
                if options["dry_run"]:
                    transaction.set_rollback(True)
        except IntegrityError as exc:
            raise CommandError("Fixture conflict; no UAT data was saved.") from exc
        state = "Validated and rolled back" if options["dry_run"] else "Created"
        self.stdout.write(f"{state}: 1 UAT set, 8 banks and 76 password accounts.")

    @staticmethod
    def _validate_environment(environment: str, confirm: str) -> None:
        if environment == "local":
            if (
                not settings.DEBUG
                or settings.PILAH_ENVIRONMENT not in ("", "local", "development")
                or settings.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3"
            ):
                raise CommandError(
                    "Local UAT fixtures require DEBUG, a local environment, and SQLite."
                )
        else:
            expected_confirmation = {
                "staging": STAGING_CONFIRMATION,
                "production": PRODUCTION_CONFIRMATION,
            }[environment]
            if (
                settings.DEBUG
                or settings.PILAH_ENVIRONMENT != environment
                or confirm != expected_confirmation
            ):
                raise CommandError(
                    f"{environment.capitalize()} requires DEBUG=false, "
                    f"PILAH_ENVIRONMENT={environment} and explicit confirmation."
                )

    @staticmethod
    def _guard_existing(credentials: dict[str, tuple[str, str]]) -> None:
        bank_ids = [uid(g, "bank", b) for g in SETS for b in "ABCDEFGH"]
        user_ids = [uid(g, "user", c) for g in SETS for c in CODES]
        # Do not adopt existing accounts, rotate passwords, or overwrite UAT work.
        if (
            BankSampah.objects.filter(pk__in=bank_ids).exists()
            or User.objects.filter(pk__in=user_ids).exists()
            or User.objects.alias(seed_email_lower=Lower("email"))
            .filter(seed_email_lower__in=[email.lower() for email, _ in credentials.values()])
            .exists()
        ):
            raise CommandError(
                "A UAT fixture or email already exists; nothing was changed. Use a clean test database or a separately reviewed reset."
            )

    @staticmethod
    def _seed_group(group: str, credentials: dict[str, tuple[str, str]]) -> None:
        now = timezone.now()
        label = "Utama" if group == "U" else "Cadangan"
        banks = Command._create_banks(group, label, now)
        users = Command._create_users(group, label, credentials, banks)
        memberships = Command._create_memberships(group, banks, users)
        waste = Command._create_waste(group, now, banks, users)
        Command._create_schedules(group, label, now, banks, users)
        Command._create_transactions(group, now, banks, users, memberships, waste)

    @staticmethod
    def _create_banks(group: str, label: str, now: datetime) -> dict[str, BankSampah]:
        bank_names = {
            "A": "Melati A",
            "B": "Melati B",
            "C": "Dahlia",
            "D": "Melati D",
            "E": "Tidak Aktif",
            "F": "Menunggu",
            "G": "Kenanga",
            "H": "Mawar",
        }
        banks = {}
        for index, code in enumerate("ABCDEFGH", 1):
            bank_status = BankSampah.Status.PENDING if code == "F" else BankSampah.Status.ACTIVE
            active = code not in ("E", "F")
            invite = secrets.token_urlsafe(32) if code in ("B", "C", "E") else ""
            invite_expires = None
            if invite:
                invite_expires = (
                    now - timedelta(days=1) if code == "C" else now + timedelta(days=14)
                )
            banks[code] = BankSampah.objects.create(
                id=uid(group, "bank", code),
                nama=f"UAT {label} {bank_names[code]}",
                alamat=f"Jl. UAT {label} {bank_names[code]} No. {index}",
                kota=f"Kota UAT {label} {code}",
                no_hp_pic=f"+628128{1 if group == 'U' else 2}{index:05d}",
                status=bank_status,
                is_active=active,
                latitude={"A": Decimal("-6.368680"), "B": Decimal("-6.367680")}.get(code),
                longitude={"A": Decimal("106.815870"), "B": Decimal("106.816870")}.get(code),
                koordinat_sumber="manual" if code in ("A", "B") else "",
                invite_token=invite,
                invite_token_expires=invite_expires,
            )
        return banks

    @staticmethod
    def _create_users(
        group: str,
        label: str,
        credentials: dict[str, tuple[str, str]],
        banks: dict[str, BankSampah],
    ) -> dict[str, User]:
        users = {}
        for index, code in enumerate(CODES, 1):
            email, password = credentials[f"{group}-{code}"]
            nasabah = code[0] in "RKAWTJ"
            multi = code.startswith("M")
            role = User.Role.NASABAH if nasabah or multi else User.Role.PENGELOLA
            roles = [User.Role.NASABAH, User.Role.PENGELOLA] if multi else [role]
            manager_banks = {
                "P1": "A",
                "P2": "B",
                "P3": "A",
                "P4": "A",
                "S1": "C",
                "S2": "D",
                "S3": "G",
                "S4": "H",
                "S5": "E",
                "S6": "F",
                "M1": "B",
                "M2": "B",
                "M3": "A",
                "M4": "A",
            }
            bank = banks.get(manager_banks.get(code, ""))
            users[code] = User.objects.create_user(
                id=uid(group, "user", code),
                email=email,
                password=password,
                nama=f"UAT {label} {code}",
                role=role,
                roles=roles,
                bank_sampah=bank,
                is_primary_pengelola=code in ("P1", "P2", "S1", "S2", "S3", "S4", "S5", "S6"),
                is_profile_complete=True,
                email_verified=True,
                no_hp=f"+62813{1 if group == 'U' else 2}{index:07d}",
                jenis_kelamin=User.Gender.FEMALE,
                tanggal_lahir=date(1985, 5, 10),
                alamat=f"Alamat UAT {label} {code}",
            )
        return users

    @staticmethod
    def _create_memberships(
        group: str, banks: dict[str, BankSampah], users: dict[str, User]
    ) -> dict[tuple[str, str], Nasabah]:
        membership_defs: list[tuple[str, str, str]] = []
        for i in range(1, 11):
            code = f"R{i:02d}"
            membership_defs.extend(
                (code, bank, status)
                for bank, status in (
                    ("A", "approved"),
                    ("B", "approved"),
                    ("C", "rejected"),
                    ("D", "pending"),
                    ("H", "pending"),
                    ("E", "approved"),
                )
            )
            membership_defs.extend(
                (f"J{i:02d}", bank, status)
                for bank, status in (
                    ("A", "approved"),
                    ("B", "pending"),
                    ("C", "rejected"),
                    ("D", "pending"),
                    ("H", "pending"),
                )
            )
            membership_defs.extend(
                (
                    (f"K{i:02d}", "D", "approved"),
                    (f"W{i:02d}", "B", "pending"),
                    (f"T{i:02d}", "C", "rejected"),
                )
            )
        membership_defs.extend(
            (code, "A" if code in ("M1", "M2") else "B", "approved")
            for code in ("M1", "M2", "M3", "M4")
        )
        memberships = {}
        for code, bank_code, status in membership_defs:
            user = users[code]
            entry = Nasabah.objects.create(
                id=uid(group, "member", code, bank_code),
                user=user,
                bank_sampah=banks[bank_code],
                nomor=f"UAT-{group}-{code}",
                nama=user.nama,
                jenis_kelamin=user.jenis_kelamin,
                tanggal_lahir=user.tanggal_lahir,
                alamat=user.alamat,
                no_hp=user.no_hp,
                email=user.email,
                status=status,
                is_active=True,
            )
            memberships[(code, bank_code)] = entry
            Saldo.objects.create(
                id=uid(group, "saldo", code, bank_code), nasabah=entry, total_saldo=0
            )
            if status in ("approved", "rejected"):
                NasabahApprovalLog.objects.create(
                    id=uid(group, "approval", code, bank_code),
                    nasabah=entry,
                    pengurus=users[
                        {
                            "A": "P1",
                            "B": "P2",
                            "C": "S1",
                            "D": "S2",
                            "E": "S5",
                            "F": "S6",
                            "G": "S3",
                            "H": "S4",
                        }[bank_code]
                    ],
                    status=status,
                    catatan="Data belum lengkap" if status == "rejected" else "Disetujui untuk UAT",
                )
        return memberships

    @staticmethod
    def _create_waste(
        group: str, now: datetime, banks: dict[str, BankSampah], users: dict[str, User]
    ) -> dict[tuple[str, str], JenisSampah]:
        waste = {}
        waste_types: dict[str, list[tuple[str, int | None]]] = {
            "A": [("PET", 4000), ("Kardus", 2000), ("Kaca", 1000)],
            "B": [("PET", 5000), ("Kaca", None)],
        }
        for bank_code, kinds in waste_types.items():
            for name, price in kinds:
                item = JenisSampah.objects.create(
                    id=uid(group, "waste", bank_code, name),
                    bank_sampah=banks[bank_code],
                    nomor=f"UAT-{name}",
                    nama_sampah=name,
                    kategori=JenisSampah.Kategori.PLASTIK,
                    is_active=True,
                )
                if price is not None:
                    catat_harga(
                        item,
                        Decimal(price),
                        now - timedelta(days=30),
                        oleh=users["P1" if bank_code == "A" else "P2"],
                    )
                waste[(bank_code, name)] = item
        return waste

    @staticmethod
    def _create_schedules(
        group: str, label: str, now: datetime, banks: dict[str, BankSampah], users: dict[str, User]
    ) -> None:
        for bank_code, count in [("A", 2), ("B", 1)]:
            for index in range(count):
                starts = now + timedelta(days=7 + index, hours=index)
                JadwalKegiatan.objects.create(
                    id=uid(group, "schedule", bank_code, str(index)),
                    bank_sampah=banks[bank_code],
                    dibuat_oleh=users["P1" if bank_code == "A" else "P2"],
                    jenis_kegiatan=(
                        JadwalKegiatan.JenisKegiatan.PENIMBANGAN
                        if bank_code == "A"
                        else JadwalKegiatan.JenisKegiatan.PENCAIRAN
                    ),
                    mulai_pada=starts,
                    selesai_pada=starts + timedelta(hours=2),
                    lokasi=f"Lokasi UAT {label} {bank_code}",
                    keterangan="Jadwal penimbangan UAT",
                    status=JadwalKegiatan.Status.DITERBITKAN,
                )

    @staticmethod
    def _transaction_specs() -> list[tuple[str, str, int, str]]:
        tx_specs = [
            (f"R{i:02d}", bank, 2 if bank == "A" else 1, "P3" if bank == "A" else "P2")
            for i in range(1, 11)
            for bank in ("A", "B")
        ]
        tx_specs += [(f"J{i:02d}", "A", 1, "P1") for i in range(1, 11)]
        tx_specs += [
            (code, "A" if code in ("M1", "M2") else "B", 1, "P1" if code in ("M1", "M2") else "P2")
            for code in ("M1", "M2", "M3", "M4")
        ]
        return tx_specs

    @staticmethod
    def _deposit_values(
        code: str, bank_code: str, index: int, now: datetime
    ) -> tuple[Decimal, datetime]:
        weight = Decimal("2.000") + index
        offset = 5 - index - (bank_code == "B")
        if code.startswith("R"):
            weight += Decimal(int(code[1:])) / 10
            offset += 2 * int(code[1:])
        return weight, now - timedelta(days=offset)

    @staticmethod
    def _create_transactions(
        group: str,
        now: datetime,
        banks: dict[str, BankSampah],
        users: dict[str, User],
        memberships: dict[tuple[str, str], Nasabah],
        waste: dict[tuple[str, str], JenisSampah],
    ) -> None:
        for code, bank_code, count, manager in Command._transaction_specs():
            member = memberships[(code, bank_code)]
            item = waste[(bank_code, "PET")]
            unit_price = Decimal({"A": 4000, "B": 5000}[bank_code])
            total = Decimal(0)
            for index in range(count):
                weight, transaction_date = Command._deposit_values(code, bank_code, index, now)
                subtotal = unit_price * weight
                tx = Transaksi.objects.create(
                    id=uid(group, "transaction", code, bank_code, str(index)),
                    nasabah=member,
                    bank_sampah=banks[bank_code],
                    dicatat_oleh=users[manager],
                    tanggal=transaction_date,
                    total_nilai=subtotal,
                    catatan="Setoran UAT",
                )
                DetailTransaksi.objects.create(
                    id=uid(group, "detail", code, bank_code, str(index)),
                    transaksi=tx,
                    jenis_sampah=item,
                    nama_sampah_snapshot=item.nama_sampah,
                    kategori_snapshot=item.kategori,
                    harga_snapshot=unit_price,
                    berat=weight,
                    subtotal=subtotal,
                )
                total += subtotal
            if code.startswith("R"):
                nominal = Decimal({"A": 1000, "B": 2000}[bank_code])
                Pencairan.objects.create(
                    id=uid(group, "payout", code, bank_code),
                    nasabah=member,
                    bank_sampah=banks[bank_code],
                    dicatat_oleh=users["P1" if bank_code == "A" else "P2"],
                    tanggal=now - timedelta(days=2 if bank_code == "B" else 1),
                    nominal=nominal,
                    metode=Pencairan.Metode.TUNAI,
                    saldo_sebelum=total,
                    saldo_sesudah=total - nominal,
                    keterangan="Pencairan UAT",
                )
                total -= nominal
            Saldo.objects.filter(nasabah=member).update(total_saldo=total)
