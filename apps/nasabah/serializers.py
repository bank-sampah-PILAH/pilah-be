from decimal import Decimal
from typing import Any

from django.db.models import Model
from rest_framework import serializers

from api.models import BankSampah, DetailTransaksi, Nasabah, NasabahApprovalLog, Saldo
from apps.nasabah.keanggotaan import (
    dapat_dibuka,
    profil_akun,
    profil_berbeda,
    punya_akun,
)
from shared_kernel.profil_rules import ProfilFieldRules


class NasabahApprovalLogSerializer(serializers.ModelSerializer[Model]):
    pengurus_email = serializers.EmailField(source="pengurus.email")

    class Meta:
        model = NasabahApprovalLog
        fields = ["id", "nasabah_id", "pengurus_email", "status", "catatan", "created_at"]


class NasabahSerializer(ProfilFieldRules, serializers.ModelSerializer[Model]):
    # Kode boleh kosong: tanpa kirim, server menomori otomatis dari ID
    # terbesar keanggotaan bank sampah ini (NAS-001 -> NAS-002, ...). Isi
    # manual masih diterima agar data lama dari aplikasi lama tetap lolos.
    kode = serializers.CharField(source="nomor", required=False, allow_blank=True, max_length=20)
    email = serializers.EmailField(required=True)
    total_saldo = serializers.SerializerMethodField()
    punya_akun = serializers.SerializerMethodField()

    class Meta:
        model = Nasabah
        fields = [
            "id",
            "kode",
            "email",
            "nama",
            "jenis_kelamin",
            "tanggal_lahir",
            "no_hp",
            "alamat",
            "tanggal_daftar",
            "is_active",
            "status",
            "total_saldo",
            "punya_akun",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "tanggal_daftar",
            "is_active",
            "status",
            "total_saldo",
            "punya_akun",
            "created_at",
        ]

    def validate_email(self, value: Any) -> Any:
        value = value.strip().lower()
        if not value:
            raise serializers.ValidationError("Email wajib diisi")
        return value

    def validate_kode(self, value: Any) -> Any:
        # Kosong diizinkan: view menomori otomatis lantaran bank sampah baru
        # diketahui di sana (current_bank), tidak pada level serializer.
        return value.strip()

    def allowed_genders(self) -> tuple[str, ...]:
        return (Nasabah.Gender.MALE, Nasabah.Gender.FEMALE)

    def validate_alamat(self, value: Any) -> Any:
        # Opsional (PIL-565): kosong diterima, tetapi yang diisi harus utuh.
        value = value.strip()
        if value and len(value) < 10:
            raise serializers.ValidationError("Alamat minimal 10 karakter")
        return value

    def get_punya_akun(self, obj: Any) -> bool:
        """Menyatakan keanggotaan ini sudah tertaut ke akun nasabah.

        Hanya penanda tampilan, supaya layar pengurus dapat menonaktifkan field
        email, satu-satunya yang terkunci begitu akun tertaut. Wewenangnya tetap
        ditegakkan di server oleh ``apps.nasabah.keanggotaan.email_terkunci``
        (PIL-288), bukan klien.
        """
        return punya_akun(obj)

    def get_total_saldo(self, obj: Any) -> Any:
        return getattr(getattr(obj, "saldo", None), "total_saldo", Decimal("0.00"))


class NasabahDetailSerializer(NasabahSerializer):
    ringkasan_transaksi = serializers.SerializerMethodField()
    profil_akun = serializers.SerializerMethodField()
    profil_berbeda = serializers.SerializerMethodField()

    class Meta(NasabahSerializer.Meta):
        fields = NasabahSerializer.Meta.fields + [
            "ringkasan_transaksi",
            "profil_akun",
            "profil_berbeda",
        ]

    def get_profil_akun(self, obj: Any) -> Any:
        """Profil yang diisikan nasabah sendiri, supaya pengurus dapat
        membandingkannya dengan catatan bank sampahnya. ``None`` tanpa akun."""
        return profil_akun(obj)

    def get_profil_berbeda(self, obj: Any) -> list[str]:
        return profil_berbeda(obj)

    def get_ringkasan_transaksi(self, obj: Any) -> Any:
        # A voided setoran (PIL-428) is no longer part of the nasabah's history totals.
        setoran = obj.transaksi.tercatat()
        items = DetailTransaksi.objects.filter(transaksi__in=setoran)
        total_kg = sum((item.berat for item in items), Decimal(0))
        last_transaction = setoran.order_by("-tanggal").first()
        return {
            "jumlah_transaksi": setoran.count(),
            "total_kg": total_kg,
            "tanggal_transaksi_terakhir": last_transaction.tanggal if last_transaction else None,
        }


class StatusSerializer(serializers.Serializer[Any]):
    is_active = serializers.BooleanField(required=True)


class SaldoSerializer(serializers.ModelSerializer[Model]):
    nasabah_id = serializers.UUIDField(source="nasabah.id")
    nasabah_nama = serializers.CharField(source="nasabah.nama")

    class Meta:
        model = Saldo
        fields = ["nasabah_id", "nasabah_nama", "total_saldo", "updated_at"]


class NasabahSelfRegistrationSerializer(serializers.Serializer[Any]):
    """Input for a calon nasabah applying to join a bank sampah (PIL-204).

    Only `bank_sampah_id` is asked for here: `nama`, `jenis_kelamin`,
    `tanggal_lahir`, `no_hp`, and `alamat` were already collected on the
    shared `complete_profile` onboarding step and are copied from the User
    by the service. `alamat` is optional there (PIL-565), so the account may
    hold an empty one and the new membership row then starts with an empty
    `alamat` too. On a reapply after a rejection, an empty account `alamat`
    leaves the row's stored one as it is (`apps.nasabah.keanggotaan.profil_tersalin`).
    """

    bank_sampah_id = serializers.UUIDField()
    # Only meaningful when reapplying after a rejection (PIL-232's appeal
    # action) — ignored on a first-time application, nothing to appeal yet.
    pesan = serializers.CharField(required=False, allow_blank=True, default="")


class NasabahSelfBankSampahSerializer(serializers.ModelSerializer[Model]):
    """The bank sampah facet of a nasabah's own membership listing.

    Deliberately smaller than `BankSampahSerializer` — a nasabah viewing
    their own membership has no use for the owning pengelola's contact
    details, only enough to identify which bank the row belongs to.
    """

    # `foto_logo` is the same logo the pengurus edits on their profile page;
    # without it the nasabah's beranda keeps showing initials after the logo
    # changes.

    class Meta:
        model = BankSampah
        fields = ["id", "nama", "kota", "alamat", "foto_logo"]
        read_only_fields = fields


class NasabahSelfApprovalLogSerializer(serializers.ModelSerializer[Model]):
    """One decision entry in a membership row's approval history, as shown
    to the nasabah themself (PIL-232). Deliberately smaller than
    `NasabahApprovalLogSerializer` (used pengurus-side), which also exposes
    `id`, `nasabah_id`, and `pengurus_email` that a nasabah has no use for.
    """

    class Meta:
        model = NasabahApprovalLog
        fields = ["status", "catatan", "created_at"]
        read_only_fields = fields


class NasabahSelfViewSerializer(serializers.ModelSerializer[Model]):
    """A calon/active nasabah's own membership row (PIL-204's beranda-first
    onboarding): status, and — only while rejected — the pengurus's reason,
    so the beranda can show it and let the user appeal by reapplying.
    """

    bank_sampah = NasabahSelfBankSampahSerializer(read_only=True)
    total_saldo = serializers.SerializerMethodField()
    dapat_dibuka = serializers.SerializerMethodField()
    alasan_penolakan = serializers.SerializerMethodField()
    riwayat_persetujuan = serializers.SerializerMethodField()

    class Meta:
        model = Nasabah
        fields = [
            "id",
            "bank_sampah",
            "status",
            "is_active",
            "dapat_dibuka",
            "total_saldo",
            "alasan_penolakan",
            "riwayat_persetujuan",
        ]
        read_only_fields = fields

    def get_total_saldo(self, obj: Nasabah) -> str:
        saldo = getattr(getattr(obj, "saldo", None), "total_saldo", Decimal("0.00"))
        return format(saldo, ".2f")

    def get_dapat_dibuka(self, obj: Nasabah) -> bool:
        """Apakah keanggotaan ini benar-benar bisa dibuka sekarang.

        Penanda tampilan saja, seperti `punya_akun` (PIL-281): keputusan
        wewenangnya tetap di server.
        """
        return dapat_dibuka(obj)

    def get_alasan_penolakan(self, obj: Nasabah) -> str | None:
        if obj.status != Nasabah.Status.REJECTED:
            return None
        log = obj.approval_logs.filter(status=NasabahApprovalLog.Status.REJECTED).first()
        return log.catatan if log else None

    def get_riwayat_persetujuan(self, obj: Nasabah) -> Any:
        return NasabahSelfApprovalLogSerializer(obj.approval_logs.all(), many=True).data
