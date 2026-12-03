import uuid
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Now

from shared_kernel.models import TimestampedModel

# Where a bank's coordinate came from (PIL-326). Kept beside the model so the
# registration payload validates against the same four values the app sends.
SUMBER_KOORDINAT = ("gps", "geocode", "tautan", "manual")


class GeocodingRequestSlot(models.Model):
    tersedia_pada = models.DateTimeField(db_default=Now())

    class Meta:
        app_label = "api"
        db_table = "geocoding_request_slot"


class BankSampah(TimestampedModel):
    class OrganizationType(models.TextChoices):
        MANDIRI = "mandiri", "Mandiri"
        INDUK = "induk", "Induk"
        UNIT = "unit", "Unit"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nama = models.CharField(max_length=150)
    alamat = models.TextField(blank=True)
    kota = models.CharField(max_length=100, blank=True)
    no_hp_pic = models.CharField(max_length=20)
    jenis_organisasi = models.CharField(
        max_length=20, choices=OrganizationType.choices, default=OrganizationType.MANDIRI
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="units",
        blank=True,
        null=True,
    )
    # S6553: blank empty string, not NULL — service code already treats the
    # field via truthiness (`wa_gateway_token or default`).
    wa_gateway_token = models.TextField(blank=True, default="")
    wa_template = models.TextField(blank=True)
    foto_logo = models.FileField(upload_to="bank_sampah/logo/", blank=True)
    foto_kegiatan = models.FileField(upload_to="bank_sampah/kegiatan/", blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    # Nullable: existing banks are backfilled by their pengelola (PIL-326),
    # not migrated — banks without coordinates must never break an endpoint.
    # Deliberately not GIS/PointField: nothing here needs spatial queries, and
    # plain decimals keep the SQLite default engine working (PIL-308/329).
    latitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, blank=True, null=True)
    # Provenance: a coordinate without its source cannot be trusted or re-checked.
    # Empty string is the backfill default for rows that predate this field.
    koordinat_sumber = models.CharField(max_length=16, blank=True, default="")
    koordinat_akurasi_m = models.DecimalField(max_digits=8, decimal_places=2, blank=True, null=True)
    invite_token = models.CharField(max_length=120, blank=True)
    invite_token_expires = models.DateTimeField(blank=True, null=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        # ponytail: single Django app label until the squash migration; db_table
        # frozen so this move is code-only with zero migrations.
        app_label = "api"
        db_table = "bank_sampah"
        ordering = ["nama"]
        # PIL-326: coordinate search filters on both decimals.
        indexes = [
            models.Index(fields=["latitude", "longitude"], name="banksampah_lat_lng_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        jenis_organisasi__in=["mandiri", "induk"],
                        parent__isnull=True,
                    )
                    | models.Q(
                        jenis_organisasi="unit",
                        parent__isnull=False,
                    )
                ),
                name="banksampah_type_parent_consistent",
            ),
            models.CheckConstraint(
                condition=~models.Q(id=models.F("parent_id")),
                name="banksampah_not_own_parent",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if (
            not self._state.adding
            and self.jenis_organisasi != self.OrganizationType.INDUK
            and self.units.exists()
        ):
            raise ValidationError(
                {"jenis_organisasi": "Bank Sampah Induk yang memiliki unit tidak dapat diturunkan."}
            )
        if self.jenis_organisasi == self.OrganizationType.UNIT and not self.parent_id:
            raise ValidationError({"parent": "Unit harus berada di bawah Bank Sampah Induk."})
        if self.jenis_organisasi != self.OrganizationType.UNIT and self.parent_id:
            raise ValidationError({"parent": "Hanya Bank Sampah Unit yang memiliki induk."})
        if self.parent_id:
            parent_type = (
                BankSampah.objects.filter(pk=self.parent_id)
                .values_list("jenis_organisasi", flat=True)
                .first()
            )
            if parent_type and parent_type != self.OrganizationType.INDUK:
                raise ValidationError({"parent": "Unit harus berada di bawah Bank Sampah Induk."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Keep hierarchy validation on the write path without running all field
        # validators and uniqueness queries for unrelated updates. Bulk writes
        # still bypass model validation and must not be used for hierarchy changes.
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.nama


class BankSampahApprovalLog(models.Model):
    class Status(models.TextChoices):
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bank_sampah = models.ForeignKey(
        BankSampah, on_delete=models.CASCADE, related_name="approval_logs"
    )
    superadmin = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="approval_logs"
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    catatan = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "api"
        db_table = "bs_approval_log"


class PengurusUtamaChangeLog(models.Model):
    """Audit changes to lead privileges without storing names or contact details."""

    class Action(models.TextChoices):
        PROMOTED = "promoted", "Promoted"
        DEMOTED = "demoted", "Demoted"
        REMOVED = "removed", "Removed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bank_sampah = models.ForeignKey(
        BankSampah, on_delete=models.PROTECT, related_name="primary_change_logs"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="primary_changes_made"
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="primary_changes_received"
    )
    action = models.CharField(max_length=16, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "api"
        db_table = "pengurus_utama_change_log"
        ordering = ["-created_at"]


class PengurusDikeluarkan(models.Model):
    """A pengurus the Pengurus Utama removed from a bank (CPBI-36).

    Removal clears ``User.bank_sampah`` (the account and its transactions stay);
    this row is what lets the API answer the removed pengurus with
    ``pengurus_dikeluarkan`` instead of the generic "not active" refusal, and it
    is the audit trail of who removed whom. Rows are never edited.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="pengeluaran"
    )
    bank_sampah = models.ForeignKey(
        BankSampah, on_delete=models.PROTECT, related_name="pengurus_dikeluarkan"
    )
    dikeluarkan_oleh = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="pengeluaran_dilakukan"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "api"
        db_table = "pengurus_dikeluarkan"
        ordering = ["-created_at"]
