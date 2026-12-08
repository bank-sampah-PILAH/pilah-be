import math
import mimetypes
import re
import uuid
from typing import Any
from urllib.parse import quote

from django.conf import settings
from django.core.cache import caches
from django.core.files.storage import default_storage
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db.models import Q, QuerySet
from django.http import FileResponse, Http404, HttpRequest
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from api.models import BankSampah, User
from apps.authentication.api import user_state_hint
from apps.bank_sampah.constants import REVIEW_BANK_ID
from apps.bank_sampah.geo import haversine_km
from apps.bank_sampah.geocoding import GeocoderTidakTersedia, cari_tempat, geocode_alamat
from apps.bank_sampah.serializers import (
    ApprovalDecisionSerializer,
    ApprovalLogSerializer,
    BankSampahApprovalListSerializer,
    BankSampahDetailSerializer,
    BankSampahDirectorySerializer,
    BankSampahRegistrationSerializer,
    BankSampahSerializer,
    InviteAcceptSerializer,
    TeamMemberSerializer,
    TeamTransferSerializer,
)
from apps.bank_sampah.services import (
    INVALID_INVITE_MESSAGE,
    SELF_REMOVAL_MESSAGE,
    ApprovalService,
    BankOnboardingService,
    IncompleteTeamProfile,
    SelfRemovalNotAllowed,
    TeamRoleChanged,
    TeamService,
)
from apps.bank_sampah.tautan import (
    AKURASI_VIEWPORT_M,
    TautanTidakTersedia,
    TautanTidakValid,
    koordinat_dari_tautan,
    perluas_tautan_pendek,
)
from shared_kernel.pagination import StandardPagination
from shared_kernel.permissions import (
    IsActivePengelola,
    IsPrimaryPengelola,
    IsRegistrationRole,
    IsSuperAdmin,
    is_review_superadmin,
)
from shared_kernel.scoping import current_bank, current_user

TEAM_INVALID_REQUEST_MESSAGE = "Permintaan tidak valid."
TEAM_NOT_FOUND_MESSAGE = "Data tidak ditemukan."
_PRAFIKS_KOTA = ("kotamadya ", "kabupaten ", "kab. ", "kota ", "kab ")


def normalisasi_kota(teks: str) -> str:
    """Wujud kanonik sebuah nama wilayah untuk pencocokan teks (PIL-329, opsi A).

    Lowercase, spasi dirapikan, dan awalan jalur administratif ("Kota",
    "Kotamadya", "Kab.", "Kabupaten") dilucuti berulang, jadi "Kota Depok",
    "KAB. DEPOK", dan "Depok" bertemu pada satu bentuk. Sisi tersimpan tetap
    dibandingkan dengan `icontains`, jadi varian yang tersimpan ("Kota Depok")
    tetap kena oleh bentuk yang dilucuti.
    """
    bentuk = re.sub(r"\s+", " ", teks.strip().lower())
    sebelum = None
    while sebelum != bentuk:
        sebelum = bentuk
        for prafiks in _PRAFIKS_KOTA:
            if bentuk.startswith(prafiks):
                bentuk = bentuk[len(prafiks) :]
                break
    return bentuk.strip()


@require_GET  # S3752: media is read-only; other methods are caller error.
def bank_sampah_activity_media(request: HttpRequest, token: str) -> FileResponse:
    try:
        name = TimestampSigner(salt="bank-sampah-kegiatan").unsign(
            token, max_age=settings.MEDIA_SIGNED_URL_MAX_AGE
        )
    except (BadSignature, SignatureExpired):
        raise Http404 from None

    if not name.startswith("bank_sampah/kegiatan/"):
        raise Http404
    try:
        media_file = default_storage.open(name, "rb")
    except FileNotFoundError:
        raise Http404 from None
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return FileResponse(media_file, content_type=content_type)


class ResolveKoordinatSerializer(serializers.Serializer):  # type: ignore[type-arg]  # stubs are generic, runtime is not
    """Exactly one of an address or a pasted Maps link, per `sumber`."""

    sumber = serializers.ChoiceField(
        choices=["alamat", "tautan"],
        error_messages={
            "required": "Sumber wajib diisi",
            "invalid_choice": "Sumber harus 'alamat' atau 'tautan'",
        },
    )
    alamat = serializers.CharField(required=False, allow_blank=True)
    kota = serializers.CharField(required=False, allow_blank=True)
    tautan = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["sumber"] == "alamat" and not attrs.get("alamat", "").strip():
            raise serializers.ValidationError({"alamat": "Alamat wajib diisi"})
        if attrs["sumber"] == "tautan" and not attrs.get("tautan", "").strip():
            raise serializers.ValidationError({"tautan": "Tautan wajib diisi"})
        return attrs


class ResolveKoordinatView(APIView):
    """Resolve a bank-sampah coordinate so the app never calls a geocoder itself."""

    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "resolve_koordinat"
    serializer_class = ResolveKoordinatSerializer

    def post(self, request: Request) -> Response:
        serializer = ResolveKoordinatSerializer(data=request.data)
        # The shared handler turns validation errors into 422; this endpoint's
        # contract fixes malformed input at 400.
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)
        data = serializer.validated_data
        if data["sumber"] == "alamat":
            return self._dari_alamat(data)
        return self._dari_tautan(data)

    def _dari_alamat(self, data: dict[str, Any]) -> Response:
        query = " ".join(
            bagian
            for bagian in (data.get("alamat", "").strip(), data.get("kota", "").strip())
            if bagian
        )
        try:
            hasil = geocode_alamat(query)
        except GeocoderTidakTersedia:
            return Response({"detail": "Layanan geocoder tidak dapat dihubungi"}, status=503)
        if hasil is None:
            return Response({"detail": "Alamat tidak ditemukan"}, status=404)
        return Response(
            {
                "latitude": hasil.latitude,
                "longitude": hasil.longitude,
                "sumber": "geocode",
                "alamat_hasil": hasil.alamat_hasil,
                "akurasi_m": hasil.akurasi_m,
            }
        )

    def _dari_tautan(self, data: dict[str, Any]) -> Response:
        try:
            koordinat = koordinat_dari_tautan(perluas_tautan_pendek(data["tautan"].strip()))
        except TautanTidakValid as exc:
            return Response({"detail": exc.alasan.value}, status=400)
        except TautanTidakTersedia:
            return Response({"detail": "Tautan tidak dapat diperluas"}, status=503)
        if koordinat is None:
            return Response({"detail": "Tautan tidak memuat koordinat"}, status=400)
        latitude, longitude, jenis = koordinat
        return Response(
            {
                "latitude": latitude,
                "longitude": longitude,
                "sumber": "tautan",
                "alamat_hasil": None,
                # A viewport centre is a guess; the app shows it as one.
                "akurasi_m": None if jenis == "pin" else AKURASI_VIEWPORT_M,
            }
        )


class CariTempatView(APIView):
    """Address search for the map picker, kept behind our own geocoder cache.

    The app can't set User-Agent in a browser and cross-origin calls to
    Nominatim are blocked; the backend also owns the provider's shared
    request limit (apps.bank_sampah.geocoding).
    """

    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "cari_tempat"

    def get(self, request: Request) -> Response:
        kueri = request.query_params.get("q", "").strip()
        if len(kueri) < 3:
            return Response({"detail": "Kata kunci minimal 3 karakter"}, status=400)
        try:
            hasil = cari_tempat(kueri)
        except GeocoderTidakTersedia:
            return Response({"detail": "Layanan geocoder tidak dapat dihubungi"}, status=503)
        return Response(
            {
                "hasil": [
                    {
                        "nama": h.alamat_hasil or f"{h.latitude}, {h.longitude}",
                        "latitude": h.latitude,
                        "longitude": h.longitude,
                    }
                    for h in hasil
                ]
            }
        )


class BankSampahMeView(APIView):
    permission_classes = [IsActivePengelola]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    serializer_class = BankSampahSerializer

    def get(self, request: Request) -> Response:
        return Response(BankSampahSerializer(current_bank(request)).data)

    def put(self, request: Request) -> Response:
        serializer = BankSampahSerializer(current_bank(request), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class SuperAdminBankSampahViewSet(viewsets.GenericViewSet):  # type: ignore[type-arg]  # stubs are generic, runtime is not
    permission_classes = [IsSuperAdmin]
    serializer_class = BankSampahApprovalListSerializer
    queryset = BankSampah.objects.all().order_by("created_at")

    def get_queryset(self) -> QuerySet[BankSampah]:
        queryset = super().get_queryset()
        if is_review_superadmin(current_user(self.request).email):
            return queryset.filter(pk=REVIEW_BANK_ID, status=BankSampah.Status.PENDING)
        return queryset

    def list(self, request: Request) -> Response:
        status_filter = request.query_params.get("status", BankSampah.Status.PENDING)
        qs = self.get_queryset()
        if status_filter in [
            BankSampah.Status.PENDING,
            BankSampah.Status.ACTIVE,
            BankSampah.Status.REJECTED,
        ]:
            qs = qs.filter(status=status_filter)
        serializer = self.get_serializer(qs, many=True)
        return Response({"count": qs.count(), "results": serializer.data})

    def retrieve(self, request: Request, pk: str | None = None) -> Response:
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request: Request, pk: str | None = None) -> Response:
        bank = self.get_object()
        serializer = ApprovalDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            log = ApprovalService.approve(
                bank, current_user(request), serializer.validated_data.get("catatan", "")
            )
        except ValueError as exc:
            return Response({"error": str(exc)}, status=400)
        return Response(
            {
                "bank_sampah": self.get_serializer(bank).data,
                "approval_log": ApprovalLogSerializer(log).data,
            }
        )

    @action(detail=True, methods=["post"], url_path="reject")
    def reject(self, request: Request, pk: str | None = None) -> Response:
        bank = self.get_object()
        serializer = ApprovalDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            log = ApprovalService.reject(
                bank, current_user(request), serializer.validated_data.get("catatan", "")
            )
        except ValueError as exc:
            return Response({"error": str(exc)}, status=400)
        return Response(
            {
                "bank_sampah": self.get_serializer(bank).data,
                "approval_log": ApprovalLogSerializer(log).data,
            }
        )


class CanBecomePengurus(IsRegistrationRole):
    """A Pengurus session, or a Nasabah one taking on the Pengurus role
    (PIL-542). Only the session's role is screened here: whether the account
    may become a Pengurus, and granting the role, is `BankOnboardingService`'s
    job."""

    message = "Hanya pengelola atau nasabah yang dapat bergabung dengan bank sampah"


class RegisterBankSampahView(APIView):
    permission_classes = [CanBecomePengurus]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    serializer_class = BankSampahRegistrationSerializer

    def post(self, request: Request) -> Response:
        serializer = BankSampahRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            bank = BankOnboardingService.register_bank_sampah(
                current_user(request), serializer.validated_data
            )
        except PermissionError as exc:
            return Response({"error": str(exc)}, status=403)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=400)
        data = BankSampahSerializer(bank).data
        data["next_step"] = user_state_hint(current_user(request))
        return Response(data, status=201)


class CanAcceptInvite(CanBecomePengurus):
    message = "Hanya pengelola atau nasabah yang dapat menerima undangan"


class AcceptInviteView(APIView):
    permission_classes = [CanAcceptInvite]
    serializer_class = InviteAcceptSerializer

    def post(self, request: Request) -> Response:
        serializer = InviteAcceptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            bank, outcome = BankOnboardingService.accept_invite(
                current_user(request), serializer.validated_data["token"]
            )
        except PermissionError as exc:
            return Response({"error": str(exc)}, status=403)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=400)
        data = BankSampahSerializer(bank).data
        data["next_step"] = user_state_hint(current_user(request))
        data["outcome"] = outcome
        data["bank_sampah_id"] = str(bank.id)
        data["bank_sampah_nama"] = bank.nama
        if outcome == "already_member":
            data["message"] = "Anda sudah terdaftar pada bank sampah ini"
        else:
            data["message"] = f"Berhasil bergabung ke Bank Sampah {bank.nama}"
        return Response(data)


class InvitePreviewThrottle(ScopedRateThrottle):
    cache = caches["auth_rate_limit"]


@method_decorator(never_cache, name="dispatch")
class PreviewInviteView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [InvitePreviewThrottle]
    throttle_scope = "invite_preview"
    serializer_class = InviteAcceptSerializer

    @extend_schema(
        responses={
            200: inline_serializer(
                name="InvitePreview", fields={"bank_sampah_nama": serializers.CharField()}
            )
        }
    )
    def post(self, request: Request) -> Response:
        serializer = InviteAcceptSerializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
            bank = BankOnboardingService.redeemable_invite_bank(serializer.validated_data["token"])
        except (serializers.ValidationError, ValueError):
            return Response({"error": INVALID_INVITE_MESSAGE}, status=400)
        return Response({"bank_sampah_nama": bank.nama})


class TeamView(APIView):
    permission_classes = [IsActivePengelola]
    serializer_class = TeamMemberSerializer

    def get(self, request: Request) -> Response:
        return Response(team_payload(request))


def team_payload(request: Request) -> dict[str, Any]:
    """The team list, shared so every team endpoint answers in the same shape."""
    members = (
        User.objects.with_role(User.Role.PENGELOLA)
        .filter(bank_sampah=current_bank(request), is_active=True)
        .order_by("-is_primary_pengelola", "nama")
    )
    return {"members": TeamMemberSerializer(members, many=True, context={"request": request}).data}


class IsTeamPrimaryPengelola(IsPrimaryPengelola):
    message = "Hanya Pengurus Utama yang dapat mengelola tim."


class TeamTransferView(APIView):
    permission_classes = [IsTeamPrimaryPengelola]
    serializer_class = TeamTransferSerializer

    def post(self, request: Request) -> Response:
        serializer = TeamTransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            TeamService.transfer_primary(current_user(request), serializer.validated_data["id"])
        except PermissionError as _exc:
            return Response(
                {"error": "Hak Pengurus Utama Anda sudah berubah, muat ulang halaman."}, status=403
            )
        except IncompleteTeamProfile:
            return Response({"error": "Pengurus ini belum melengkapi profil."}, status=404)
        except ValueError as _exc:
            return Response({"error": TEAM_INVALID_REQUEST_MESSAGE}, status=400)
        except LookupError as _exc:
            return Response({"error": TEAM_NOT_FOUND_MESSAGE}, status=404)
        return Response(team_payload(request))


class TeamPrimaryChangeView(APIView):
    permission_classes = [IsTeamPrimaryPengelola]
    serializer_class = TeamTransferSerializer
    primary = True

    def post(self, request: Request) -> Response:
        serializer = TeamTransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            TeamService.set_primary(
                current_user(request), serializer.validated_data["id"], primary=self.primary
            )
        except PermissionError as _exc:
            return Response(
                {"error": "Hak Pengurus Utama Anda sudah berubah, muat ulang halaman."}, status=403
            )
        except TeamRoleChanged:
            return Response(
                {"error": "Jabatan pengurus sudah berubah, muat ulang daftar tim."}, status=400
            )
        except IncompleteTeamProfile:
            return Response({"error": "Pengurus ini belum melengkapi profil."}, status=404)
        except ValueError as _exc:
            return Response({"error": TEAM_INVALID_REQUEST_MESSAGE}, status=400)
        except LookupError as _exc:
            return Response({"error": TEAM_NOT_FOUND_MESSAGE}, status=404)
        return Response(team_payload(request))


class TeamDemoteView(TeamPrimaryChangeView):
    primary = False


class TeamMemberView(APIView):
    permission_classes = [IsTeamPrimaryPengelola]
    serializer_class = TeamMemberSerializer

    def delete(self, request: Request, pk: uuid.UUID) -> Response:
        try:
            TeamService.remove_member(current_user(request), pk)
        except PermissionError:
            return Response(
                {"error": "Anda tidak memiliki izin untuk menghapus anggota ini."}, status=403
            )
        except SelfRemovalNotAllowed:
            return Response({"error": SELF_REMOVAL_MESSAGE}, status=400)
        except ValueError:
            return Response({"error": TEAM_INVALID_REQUEST_MESSAGE}, status=400)
        except LookupError:
            return Response({"error": TEAM_NOT_FOUND_MESSAGE}, status=404)
        return Response(status=204)


class GenerateInviteView(APIView):
    permission_classes = [IsPrimaryPengelola]
    serializer_class = InviteAcceptSerializer

    def get(self, request: Request) -> Response:
        origin = settings.PILAH_WEB_ORIGIN
        if not origin:
            return Response({"error": "Tautan undangan sementara tidak tersedia."}, status=503)
        return Response(self._invite_data(current_bank(request), origin))

    def post(self, request: Request) -> Response:
        origin = settings.PILAH_WEB_ORIGIN
        if not origin:
            return Response({"error": "Tautan undangan sementara tidak tersedia."}, status=503)
        bank = current_bank(request)
        TeamService.generate_invite(bank)
        return Response(self._invite_data(bank, origin), status=201)

    @staticmethod
    def _invite_data(bank: BankSampah, origin: str) -> dict[str, Any]:
        token = bank.invite_token or None
        origin = origin.rstrip("/")
        return {
            "token": token,
            "invite_url": f"{origin}/#/invite/{quote(token, safe='')}" if token else None,
            "expires_at": bank.invite_token_expires if token else None,
        }


def _joinable_banks() -> QuerySet[BankSampah]:
    """Banks calon nasabah may join, shared by the directory list and detail."""
    return (
        BankSampah.objects.filter(status=BankSampah.Status.ACTIVE, is_active=True)
        .exclude(jenis_organisasi=BankSampah.OrganizationType.INDUK)
        .order_by("nama")
    )


def _discoverable_banks() -> QuerySet[BankSampah]:
    """Approved banks, including those temporarily inactive, without parent organizations."""
    return (
        BankSampah.objects.filter(status=BankSampah.Status.ACTIVE)
        .exclude(jenis_organisasi=BankSampah.OrganizationType.INDUK)
        .order_by("nama")
    )


JARAK_MAKSIMAL_KM = 100  # Radius cap: the directory is join-distance, not intercity freight.


class BankSampahDiscoveryQuerySerializer(serializers.Serializer):  # type: ignore[type-arg]
    """Shared discovery opt-in for directory and detail requests."""

    include_inactive = serializers.BooleanField(required=False, default=False)


class BankSampahLokasiQuerySerializer(BankSampahDiscoveryQuerySerializer):
    """Validates the coordinate trio of the directory list (PIL-314).

    All-or-nothing: half a coordinate pair pinpoints nothing, so any
    incomplete combination is rejected rather than silently reduced to a
    keyword search.
    """

    latitude = serializers.FloatField(required=False)
    longitude = serializers.FloatField(required=False)
    radius_km = serializers.FloatField(required=False)
    sort = serializers.CharField(required=False)
    include_nearby = serializers.BooleanField(required=False, default=False)

    _WILAYAH = {"latitude": (-90, 90), "longitude": (-180, 180)}

    def validate_latitude(self, value: float) -> float:
        if not math.isfinite(value) or not -90 <= value <= 90:
            raise serializers.ValidationError("Lintang harus di antara -90 dan 90")
        return value

    def validate_longitude(self, value: float) -> float:
        if not math.isfinite(value) or not -180 <= value <= 180:
            raise serializers.ValidationError("Bujur harus di antara -180 dan 180")
        return value

    def validate_radius_km(self, value: float) -> float:
        # NaN lolos semua perbandingan, jadi tolak nilai tak hingga lebih dulu.
        if not math.isfinite(value) or value <= 0 or value > JARAK_MAKSIMAL_KM:
            raise serializers.ValidationError(
                f"Radius harus lebih dari 0 dan maksimal {JARAK_MAKSIMAL_KM} km"
            )
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        hadir = [k for k in ("latitude", "longitude", "radius_km") if k in attrs]
        if hadir and len(hadir) != 3:
            raise serializers.ValidationError(
                "latitude, longitude, dan radius_km dikirim bersamaan atau tidak sama sekali"
            )
        if attrs.get("sort") == "distance" and "radius_km" not in attrs:
            raise serializers.ValidationError("sort=distance membutuhkan koordinat lengkap")
        if attrs["include_nearby"] and "radius_km" not in attrs:
            raise serializers.ValidationError("include_nearby membutuhkan koordinat lengkap")
        return attrs


class BankSampahDirectoryView(ListAPIView[BankSampah]):
    """Lists bank sampah a calon nasabah can apply to join.

    Excludes `induk` organizations — they are administrative parents with no
    direct membership of their own; a nasabah joins one of their `unit`
    branches, or a standalone `mandiri` bank sampah, instead.

    `q` searches nama/alamat/kota (PIL-308); `kota` matches the normalized
    region text (PIL-329 option A): prefix variants "Kota"/"Kab." collapse,
    so a stored "Kota Depok" answers both "depok" and "Kota Depok".

    The coordinate trio (latitude/longitude/radius_km) turns the list into a
    distance search (PIL-314): only banks with stored coordinates qualify,
    rows leave the radius circle are dropped, and every row gains a
    `jarak_km` string. Sorting and pagination then happen in Python — the
    full filtered set is sorted once (jarak asc with nama as tie-break, or
    plain nama), and standard page slicing follows, so page 2 is always ranks
    3+ of the full ordering, never a fresh sort of the current page.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = BankSampahDirectorySerializer  # type: ignore[assignment]  # DRF stubs type serializer_class too narrowly
    pagination_class = StandardPagination
    _include_inactive = False

    def get_serializer_context(self) -> dict[str, Any]:
        return {**super().get_serializer_context(), "include_inactive": self._include_inactive}

    def get_queryset(self) -> QuerySet[BankSampah]:
        qs = _discoverable_banks() if self._include_inactive else _joinable_banks()
        q = (self.request.query_params.get("q") or "").strip()
        # Threshold mirrors JenisSampahViewSet: a single character is noise.
        if len(q) >= 2:
            terms = Q(nama__icontains=q) | Q(alamat__icontains=q) | Q(kota__icontains=q)
            kota_normal = normalisasi_kota(q)
            if kota_normal:
                terms |= Q(kota__icontains=kota_normal)
            qs = qs.filter(terms)
        kota = (self.request.query_params.get("kota") or "").strip()
        if kota:
            # Bandingkan bentuk normal dan asli: normalisasi merapatkan spasi,
            # sedangkan kota tersimpan bisa memuat spasi ganda ("Jakarta  Selatan").
            qs = qs.filter(Q(kota__icontains=normalisasi_kota(kota)) | Q(kota__icontains=kota))
        return qs

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lokasi = BankSampahLokasiQuerySerializer(data=request.query_params)
        # Issue contract wants 422 for bad filter input, not DRF's default 400.
        try:
            lokasi.is_valid(raise_exception=True)
        except serializers.ValidationError as exc:
            return Response({"errors": exc.detail}, status=422)
        params = lokasi.validated_data
        self._include_inactive = params["include_inactive"]
        if params.get("sort") == "distance" or "radius_km" in params:
            return self._list_dengan_jarak(params)
        # Aplikasi terpasang yang lama membaca daftar polos; amplop hanya
        # dikirim saat klien benar-benar meminta halaman.
        if not ({"page", "page_size"} & request.query_params.keys()):
            queryset = self.filter_queryset(self.get_queryset())
            return Response(self.get_serializer(queryset, many=True).data)
        return super().list(request, *args, **kwargs)

    def _list_dengan_jarak(self, params: dict[str, Any]) -> Response:
        """Distance mode (PIL-314): radius filter, optional distance sort.

        The whole filtered set is scored and sorted once, then paginated, so
        page 2 is always ranks page_size+1.. of the full ordering — never a
        re-sort of just the current page.
        """
        lat, lng = params["latitude"], params["longitude"]
        kunci = (
            (lambda item: (item[1], item[0].nama))
            if params.get("sort") == "distance"
            else (lambda item: item[0].nama)  # location mode without sort stays nama-ordered
        )
        kandidat = sorted(
            (
                (
                    bank,
                    haversine_km(lat, lng, float(str(bank.latitude)), float(str(bank.longitude))),
                )
                for bank in self.get_queryset().filter(
                    latitude__isnull=False, longitude__isnull=False
                )
            ),
            key=kunci,
        )
        radius = params["radius_km"]
        dalam_radius = [(bank, jarak) for bank, jarak in kandidat if jarak <= radius]
        if params["include_nearby"] and len(dalam_radius) < 20:
            luar_radius = sorted(
                ((bank, jarak) for bank, jarak in kandidat if jarak > radius),
                key=lambda item: (item[1], item[0].nama),
            )
            kandidat = dalam_radius + luar_radius[:20]
        else:
            kandidat = dalam_radius
        paginator = StandardPagination()
        # Potong dulu, baru serialisasi: halaman 2 tidak mengulang kerja halaman 1.
        # StandardPagination selalu aktif di view ini, jadi hasilnya list;
        # `or []` hanya memuaskan tipe stub.
        page = paginator.paginate_queryset(kandidat, self.request, view=self) or []
        konteks = self.get_serializer_context()
        rows = [
            {
                **BankSampahDirectorySerializer(bank, context=konteks).data,
                "jarak_km": f"{jarak:.2f}",
                **({"dalam_radius": jarak <= radius} if params["include_nearby"] else {}),
            }
            for bank, jarak in page
        ]
        return paginator.get_paginated_response(rows)


class BankSampahDetailView(RetrieveAPIView[BankSampah]):
    """Detail of one approved bank: profile, status, layanan, and coordinates.

    Inactive banks require the discovery opt-in. Pending/rejected/induk
    banks remain excluded, regardless of the option.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = BankSampahDetailSerializer  # type: ignore[assignment]  # DRF stubs type serializer_class too narrowly
    _include_inactive = False

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        discovery = BankSampahDiscoveryQuerySerializer(data=request.query_params)
        try:
            discovery.is_valid(raise_exception=True)
        except serializers.ValidationError as exc:
            return Response({"errors": exc.detail}, status=422)
        self._include_inactive = discovery.validated_data["include_inactive"]
        return super().retrieve(request, *args, **kwargs)

    def get_queryset(self) -> QuerySet[BankSampah]:
        # Prefetch riwayat harga layanan: tanpa ini serialisasi detail query per layanan.
        banks = _discoverable_banks() if self._include_inactive else _joinable_banks()
        return banks.prefetch_related("jenis_sampah__riwayat_harga")
