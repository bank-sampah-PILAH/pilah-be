from collections.abc import Mapping
from typing import Any

from django.conf import settings
from django.core.signing import TimestampSigner
from django.db.models import Model
from django.urls import reverse
from rest_framework import serializers

from api.models import BankSampah, BankSampahApprovalLog, User
from apps.bank_sampah.models import SUMBER_KOORDINAT
from apps.waste_catalog.serializers import DirectoryLayananSerializer
from shared_kernel.validators import normalize_indonesian_phone


def validate_image_upload(value: Any, label: str) -> Any:
    name = getattr(value, "name", str(value)).lower()
    if not name.endswith((".jpg", ".jpeg", ".png")):
        raise serializers.ValidationError(f"{label} harus berformat JPG, JPEG, atau PNG")
    if getattr(value, "size", 0) > 5 * 1024 * 1024:
        raise serializers.ValidationError(f"Ukuran {label.lower()} maksimal 5 MB")
    return value


# One rule set for both the pengelola serializer and the registration
# serializer — no reason for two serializers to disagree about a range.
def validate_latitude(value: Any) -> Any:
    if value is not None and not -90 <= value <= 90:
        raise serializers.ValidationError("Lintang harus di antara -90 dan 90")
    return value


def validate_longitude(value: Any) -> Any:
    if value is not None and not -180 <= value <= 180:
        raise serializers.ValidationError("Bujur harus di antara -180 dan 180")
    return value


class BankSampahSerializer(serializers.ModelSerializer[Model]):
    pengelola = serializers.SerializerMethodField()
    koordinat_sumber = serializers.ChoiceField(
        choices=SUMBER_KOORDINAT,
        required=False,
        allow_blank=True,
        error_messages={"invalid_choice": "Sumber koordinat tidak dikenal"},
    )
    koordinat_akurasi_m = serializers.DecimalField(
        required=False, allow_null=True, max_digits=8, decimal_places=2, min_value=0
    )

    class Meta:
        model = BankSampah
        fields = [
            "id",
            "nama",
            "alamat",
            "kota",
            "no_hp_pic",
            "wa_gateway_token",
            "latitude",
            "longitude",
            "koordinat_sumber",
            "koordinat_akurasi_m",
            "foto_logo",
            "status",
            "is_active",
            "created_at",
            "pengelola",
        ]
        read_only_fields = ["id", "status", "is_active", "created_at", "pengelola"]

    def validate_latitude(self, value: Any) -> Any:
        return validate_latitude(value)

    def validate_longitude(self, value: Any) -> Any:
        return validate_longitude(value)

    def update(self, instance: Model, validated_data: dict[str, Any]) -> Model:
        changed = any(
            field in validated_data and validated_data[field] != getattr(instance, field)
            for field in ("latitude", "longitude")
        )
        if changed:
            if "koordinat_sumber" not in validated_data:
                validated_data["koordinat_sumber"] = ""
                validated_data["koordinat_akurasi_m"] = None
            elif "koordinat_akurasi_m" not in validated_data:
                validated_data["koordinat_akurasi_m"] = None
        return super().update(instance, validated_data)

    def validate_nama(self, value: Any) -> Any:
        if len(value.strip()) < 3:
            raise serializers.ValidationError("Nama bank sampah wajib diisi")
        return value.strip()

    def validate_no_hp_pic(self, value: Any) -> Any:
        try:
            return normalize_indonesian_phone(value)
        except serializers.ValidationError as err:
            raise serializers.ValidationError("Format nomor tidak valid") from err

    def validate_foto_logo(self, value: Any) -> Any:
        return validate_image_upload(value, "Foto logo")

    def get_pengelola(self, obj: Any) -> Any:
        user = obj.users.with_role("pengelola").filter(is_active=True).first()
        if not user:
            return None
        return {"id": str(user.id), "nama": user.nama, "email": user.email}


class BankSampahRegistrationSerializer(serializers.Serializer[Any]):
    nama = serializers.CharField(required=True, max_length=100)
    alamat = serializers.CharField(required=True)
    kota = serializers.CharField(required=False, allow_blank=True, max_length=100)
    no_hp_pic = serializers.CharField(required=True)
    foto_kegiatan = serializers.FileField(required=True)
    latitude = serializers.DecimalField(
        required=False, allow_null=True, max_digits=9, decimal_places=6
    )
    longitude = serializers.DecimalField(
        required=False, allow_null=True, max_digits=9, decimal_places=6
    )
    koordinat_sumber = serializers.ChoiceField(
        choices=SUMBER_KOORDINAT,
        required=False,
        allow_blank=True,
        error_messages={"invalid_choice": "Sumber koordinat tidak dikenal"},
    )
    koordinat_akurasi_m = serializers.DecimalField(
        required=False,
        allow_null=True,
        max_digits=8,
        decimal_places=2,
        min_value=0,
    )

    def validate_latitude(self, value: Any) -> Any:
        return validate_latitude(value)

    def validate_longitude(self, value: Any) -> Any:
        return validate_longitude(value)

    def validate_nama(self, value: Any) -> Any:
        value = value.strip()
        if len(value) < 3:
            raise serializers.ValidationError("Nama Bank Sampah wajib diisi (minimal 3 karakter)")
        return value

    def validate_alamat(self, value: Any) -> Any:
        value = value.strip()
        if len(value) < 10:
            raise serializers.ValidationError(
                "Alamat lengkap wajib diisi untuk keperluan verifikasi lokasi"
            )
        return value

    def validate_no_hp_pic(self, value: Any) -> Any:
        return normalize_indonesian_phone(value)

    def validate_foto_kegiatan(self, value: Any) -> Any:
        if not value:
            raise serializers.ValidationError("Foto kegiatan wajib diunggah sebagai bukti validasi")
        return validate_image_upload(value, "Foto kegiatan")


class BankSampahApprovalListSerializer(serializers.ModelSerializer[Model]):
    pengelola_utama = serializers.SerializerMethodField()
    pengelola_utama_list = serializers.SerializerMethodField()
    foto_kegiatan = serializers.SerializerMethodField()

    class Meta:
        model = BankSampah
        fields = [
            "id",
            "nama",
            "alamat",
            "kota",
            "no_hp_pic",
            "foto_kegiatan",
            "status",
            "created_at",
            "pengelola_utama",
            "pengelola_utama_list",
        ]

    def get_pengelola_utama(self, obj: Any) -> Any:
        user = (
            obj.users.filter(is_primary_pengelola=True, is_active=True)
            .order_by("nama", "pk")
            .first()
        )
        if not user:
            return None
        return {"id": str(user.id), "nama": user.nama, "email": user.email, "no_hp": user.no_hp}

    def get_pengelola_utama_list(self, obj: Any) -> list[dict[str, str]]:
        users = obj.users.filter(is_primary_pengelola=True, is_active=True).order_by("nama", "pk")
        return [
            {"id": str(user.id), "nama": user.nama, "email": user.email, "no_hp": user.no_hp}
            for user in users
        ]

    def get_foto_kegiatan(self, obj: Any) -> str | None:
        if not obj.foto_kegiatan:
            return None
        if settings.GS_BUCKET_NAME:
            return str(obj.foto_kegiatan.url)

        request = self.context.get("request")
        if request is None:
            return None
        token = TimestampSigner(salt="bank-sampah-kegiatan").sign(obj.foto_kegiatan.name)
        return str(
            request.build_absolute_uri(
                reverse("bank-sampah-activity-media", kwargs={"token": token})
            )
        )


class ApprovalDecisionSerializer(serializers.Serializer[Any]):
    catatan = serializers.CharField(required=False, allow_blank=True)


class ApprovalLogSerializer(serializers.ModelSerializer[Model]):
    superadmin_email = serializers.EmailField(source="superadmin.email")

    class Meta:
        model = BankSampahApprovalLog
        fields = ["id", "bank_sampah_id", "superadmin_email", "status", "catatan", "created_at"]


class TeamMemberSerializer(serializers.ModelSerializer[Model]):
    is_current_user = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "nama",
            "email",
            "role",
            "is_primary_pengelola",
            "is_current_user",
            "created_at",
        ]

    def get_is_current_user(self, obj: Any) -> Any:
        request = self.context.get("request")
        return bool(request and request.user.id == obj.id)


class InviteAcceptSerializer(serializers.Serializer[Any]):
    token = serializers.CharField(required=False, allow_blank=True, max_length=120)
    invite_token = serializers.CharField(
        required=False, allow_blank=True, max_length=120, write_only=True
    )

    def validate(self, attrs: Mapping[str, Any]) -> dict[str, Any]:
        mutable = dict(attrs)
        token = mutable.get("token") or mutable.get("invite_token")
        if not token:
            raise serializers.ValidationError({"token": ["Token undangan wajib diisi"]})
        mutable["token"] = token
        return mutable


class BankSampahDirectorySerializer(serializers.ModelSerializer[Model]):
    """Public-facing listing for the calon-nasabah bank-sampah picker.

    Deliberately excludes `pengelola`, `no_hp_pic`, and `wa_gateway_token` —
    `BankSampahSerializer` carries those for the owning pengelola, not for a
    prospective member browsing banks to join.
    """

    class Meta:
        model = BankSampah
        fields = ["id", "nama", "alamat", "kota", "is_active", "latitude", "longitude", "foto_logo"]

    def get_fields(self) -> dict[str, Any]:
        fields = super().get_fields()
        if not self.context.get("include_inactive", False):
            fields.pop("is_active")
        return fields


class BankSampahDetailSerializer(serializers.ModelSerializer[Model]):
    """Directory entry plus what a detail page needs: status and layanan.

    Layanan comes from the bank's active jenis sampah (waste_catalog context
    via its public DTO, PIL-308).
    """

    layanan = serializers.SerializerMethodField()

    class Meta:
        model = BankSampah
        fields = [
            "id",
            "nama",
            "alamat",
            "kota",
            "status",
            "is_active",
            "latitude",
            "longitude",
            "foto_logo",
            "layanan",
        ]

    def get_layanan(self, obj: BankSampah) -> Any:
        # .all() memakai cache prefetch; .filter() justru memicu query baru.
        active = sorted(
            (jenis for jenis in obj.jenis_sampah.all() if jenis.is_active),
            key=lambda jenis: jenis.nomor,
        )
        return DirectoryLayananSerializer(active, many=True).data


class TeamTransferSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
