"""Public port of the membership context.

Read/write access to Nasabah rows from other contexts goes through here so
the locking and eligibility rules live in one place. Callers needing the
row lock must already be inside @transaction.atomic.
"""

from collections.abc import Iterable
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db.models import F, Q, QuerySet, Value
from django.db.models.functions import Coalesce
from rest_framework.request import Request

from api.models import BankSampah, Nasabah, User
from apps.nasabah.keanggotaan import filter_dapat_dibuka as _filter_dapat_dibuka
from apps.nasabah.keanggotaan import profil_tersalin as _profil_tersalin


def filter_dapat_dibuka(keanggotaan: QuerySet[Nasabah]) -> QuerySet[Nasabah]:
    """Narrow a Nasabah queryset to the memberships their owner may open.

    Exposed here so another bounded context can ask the "dapat dibuka"
    question without importing apps.nasabah.keanggotaan directly, which
    tests/test_architecture.py forbids: a cross-context import must name
    apps.<bc>.api or its serializers. The one caller is apps/jadwal (PIL-235).

    The rule itself still lives once, in apps.nasabah.keanggotaan; this
    delegates rather than restating it. It is a function rather than an
    aliased import because an import that nothing in this module calls reads
    as dead to a static analyser, however the alias is spelled.
    """
    return _filter_dapat_dibuka(keanggotaan)


def profil_tersalin(user: User) -> dict[str, Any]:
    """What an account may write onto an existing membership row (PIL-565).

    For apps/authentication, which refreshes a rejected row on reapply. The
    rule lives once, in apps.nasabah.keanggotaan; this delegates.
    """
    return _profil_tersalin(user)


def _eligible_in(bank: BankSampah) -> QuerySet[Nasabah]:
    return Nasabah.objects.filter(bank_sampah=bank, is_active=True, status=Nasabah.Status.APPROVED)


def _eligible(bank: BankSampah, nasabah_id: UUID) -> QuerySet[Nasabah]:
    return _eligible_in(bank).filter(id=nasabah_id)


def get_locked_nasabah(bank: BankSampah, nasabah_id: UUID) -> Nasabah | None:
    return _eligible(bank, nasabah_id).select_for_update().first()


def get_eligible_nasabah_map(bank: BankSampah, nasabah_ids: Iterable[UUID]) -> dict[UUID, Nasabah]:
    """Same eligibility as `get_locked_nasabah`, for many nasabah in one query and no row lock.

    Saldo comes along; a nasabah who is not eligible is absent from the result.
    """
    rows = _eligible_in(bank).filter(id__in=list(nasabah_ids)).select_related("saldo")
    return {nasabah.id: nasabah for nasabah in rows}


_KANDIDAT_URUTAN = {
    "nama": "nama",
    "-nama": "-nama",
    "saldo": "saldo_nilai",
    "-saldo": "-saldo_nilai",
}


def kandidat_pencairan(
    bank: BankSampah,
    *,
    search: str = "",
    saldo_min: Decimal = Decimal(0),
    ordering: str = "nama",
    termasuk_kosong: bool = False,
) -> QuerySet[Nasabah]:
    """Nasabah a pengurus can still pay out: active, approved, with at least Rp 1.

    One place for the "memenuhi syarat" rule so the picker and the batch builder agree.
    `termasuk_kosong` is only for showing: the picker lists nasabah without saldo too, so the
    pengurus sees why they cannot be chosen. A draft still never takes them.
    """
    # A nasabah who never transacted has no Saldo row yet: that reads as Rp 0.
    qs = (
        Nasabah.objects.filter(bank_sampah=bank, is_active=True, status=Nasabah.Status.APPROVED)
        .select_related("saldo")
        .annotate(saldo_nilai=Coalesce(F("saldo__total_saldo"), Value(Decimal(0))))
        .filter(saldo_nilai__gte=saldo_min if termasuk_kosong else max(saldo_min, Decimal(1)))
    )
    if len(search) >= 2:
        qs = qs.filter(
            Q(nama__icontains=search) | Q(nomor__icontains=search) | Q(no_hp__icontains=search)
        )
    return qs.order_by(_KANDIDAT_URUTAN[ordering], "nomor")


def aktif_keanggotaan(request: Request) -> Nasabah:
    """Resolve the caller's eligible membership for a nasabah-me endpoint.

    Delegates to MembershipService so the keanggotaan_id picking and the 422
    "pilihan" membership picker stay single-sourced (PIL-244 announcement
    scoping uses the same rule as the beranda endpoints).
    """
    # Lazy: nasabah.home pulls ledger/reporting ports, which import this
    # module — a top-level import would be circular.
    from apps.nasabah.home import MembershipService

    return MembershipService.get_active_membership(request)
