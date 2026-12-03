from typing import Any

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest

from api.models import (
    BankSampah,
    BankSampahApprovalLog,
    DetailTransaksi,
    JenisSampah,
    Nasabah,
    Pencairan,
    PencairanRevisi,
    Saldo,
    Transaksi,
    User,
)


def _prepare_admin_roles(user: User, role: str) -> None:
    # Admin exposes the primary role, not the assignment list. Prepare that
    # hidden value before ModelForm calls User.clean(), preserving other roles.
    if user._state.adding and user.roles == []:
        user.roles = [role]
    elif isinstance(user.roles, list) and role in User.Role.values and role not in user.roles:
        user.roles = [*user.roles, role]


class AssignedRolesCreationForm(AdminUserCreationForm):  # type: ignore[type-arg]
    def clean(self) -> dict[str, Any] | None:
        data = super().clean()
        _prepare_admin_roles(self.instance, self.cleaned_data.get("role", self.instance.role))
        return data


class AssignedRolesChangeForm(UserChangeForm):  # type: ignore[type-arg]
    def clean(self) -> dict[str, Any] | None:
        data = super().clean()
        _prepare_admin_roles(self.instance, self.cleaned_data.get("role", self.instance.role))
        return data


@admin.register(User)
class UserAdmin(BaseUserAdmin):  # type: ignore[type-arg]  # stubs are generic, runtime is not
    add_form = AssignedRolesCreationForm
    form = AssignedRolesChangeForm
    # Bulk deletion cannot enforce the per-user lead restriction.
    actions = None
    ordering = ("email",)
    list_display = (
        "email",
        "nama",
        "role",
        "bank_sampah",
        "is_profile_complete",
        "is_primary_pengelola",
        "is_active",
    )
    list_filter = ("role", "is_profile_complete", "is_primary_pengelola", "is_active")
    search_fields = ("email", "nama")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Profile", {"fields": ("nama", "google_id", "no_hp", "jenis_kelamin", "tanggal_lahir")}),
        (
            "Access",
            {
                "fields": (
                    "role",
                    "bank_sampah",
                    "is_profile_complete",
                    "is_primary_pengelola",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Dates", {"fields": ("last_login", "created_at", "updated_at")}),
    )
    readonly_fields = ("created_at", "updated_at", "last_login")

    def get_readonly_fields(self, request: HttpRequest, obj: User | None = None) -> tuple[str, ...]:
        fields: tuple[str, ...] = (*self.readonly_fields, "is_primary_pengelola")
        if obj and obj.is_primary_pengelola:
            fields += ("bank_sampah",)
            if obj.is_active:
                fields += ("is_active",)
            if obj.is_profile_complete:
                fields += ("is_profile_complete",)
        return fields

    @staticmethod
    def _guard_primary_changes(current: User, obj: User, changed: set[str]) -> None:
        if not current.is_primary_pengelola:
            return
        if "bank_sampah" in changed or ("is_active" in changed and not obj.is_active):
            raise PermissionDenied("Kelola jabatan Pengurus Utama melalui halaman tim.")
        if "is_profile_complete" in changed and not obj.is_profile_complete:
            raise PermissionDenied("Profil Pengurus Utama tidak dapat dinonaktifkan.")

    def save_model(self, request: HttpRequest, obj: User, form: Any, change: bool) -> None:
        if not change:
            super().save_model(request, obj, form, change)
            return
        with transaction.atomic():
            snapshot = User.objects.get(pk=obj.pk)
            if snapshot.bank_sampah_id:
                BankSampah.objects.select_for_update().get(pk=snapshot.bank_sampah_id)
            current = User.objects.select_for_update().get(pk=obj.pk)
            if snapshot.bank_sampah_id != current.bank_sampah_id:
                raise PermissionDenied("Data tim berubah. Muat ulang halaman dan coba lagi.")
            changed = set(form.changed_data)
            self._guard_primary_changes(current, obj, changed)
            # A concurrent promotion must not be silently lost by this stale form.
            obj.is_primary_pengelola = current.is_primary_pengelola
            # The admin form does not expose roles. Preserve current assignments,
            # adding a newly selected primary role without dropping PENGELOLA.
            obj.roles = list(current.roles)
            if obj.role not in obj.roles:
                obj.roles.append(obj.role)
            if current.is_primary_pengelola and User.Role.PENGELOLA not in obj.roles:
                raise PermissionDenied("Pengurus Utama harus memiliki peran Pengurus.")
            if "bank_sampah" not in changed:
                obj.bank_sampah_id = current.bank_sampah_id
            if "is_active" not in changed:
                obj.is_active = current.is_active
            if "is_profile_complete" not in changed:
                obj.is_profile_complete = current.is_profile_complete
            super().save_model(request, obj, form, change)

    def has_delete_permission(self, request: HttpRequest, obj: User | None = None) -> bool:
        if obj and obj.is_primary_pengelola:
            return False
        return bool(super().has_delete_permission(request, obj))

    def delete_model(self, request: HttpRequest, obj: User) -> None:
        with transaction.atomic():
            snapshot = User.objects.get(pk=obj.pk)
            if snapshot.bank_sampah_id:
                BankSampah.objects.select_for_update().get(pk=snapshot.bank_sampah_id)
            current = User.objects.select_for_update().get(pk=obj.pk)
            if current.bank_sampah_id != snapshot.bank_sampah_id or current.is_primary_pengelola:
                raise PermissionDenied("Pengurus Utama tidak dapat dihapus melalui admin.")
            super().delete_model(request, current)

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "nama",
                    "password1",
                    "password2",
                    "role",
                    "is_staff",
                    "is_superuser",
                ),
            },
        ),
    )


admin.site.register(BankSampah)
admin.site.register(Nasabah)
admin.site.register(Saldo)
admin.site.register(JenisSampah)
admin.site.register(Transaksi)
admin.site.register(DetailTransaksi)
admin.site.register(BankSampahApprovalLog)


@admin.register(Pencairan)
class PencairanAdmin(admin.ModelAdmin):  # type: ignore[type-arg]  # stubs are generic, runtime is not
    # Read-only: writes must go through PencairanService so Saldo moves with the row.
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Pencairan | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Pencairan | None = None) -> bool:
        return False


@admin.register(PencairanRevisi)
class PencairanRevisiAdmin(admin.ModelAdmin):  # type: ignore[type-arg]  # stubs are generic, runtime is not
    # Append-only audit trail: admins may read old versions, never change them.
    list_display = ("pencairan", "versi", "nominal", "tanggal", "alasan", "diubah_oleh")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: PencairanRevisi | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: PencairanRevisi | None = None
    ) -> bool:
        return False
