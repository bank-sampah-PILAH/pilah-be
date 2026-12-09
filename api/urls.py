from django.urls import include, path
from rest_framework.routers import DefaultRouter

# ponytail: views live in their canonical bounded-context homes; routes and
# names are frozen so this compose is behavior-neutral.
from apps.announcement.views import (
    NasabahPengumumanBacaView,
    NasabahPengumumanBerandaView,
    NasabahPengumumanDetailView,
    NasabahPengumumanListView,
    PengumumanViewSet,
)
from apps.authentication.views import (
    AuthMeView,
    CompleteProfileView,
    DiscardRegistrationView,
    GoogleAuthView,
    GoogleOAuthCallbackView,
    GoogleOAuthStartView,
    GoogleRegistrationView,
    LogoutView,
    PasswordLoginView,
    RefreshTokenView,
    RoleChangeView,
    SwitchRoleView,
)
from apps.bank_sampah.views import (
    AcceptInviteView,
    BankSampahDetailView,
    BankSampahDirectoryView,
    BankSampahMeView,
    CariTempatView,
    GenerateInviteView,
    PreviewInviteView,
    RegisterBankSampahView,
    ResolveKoordinatView,
    SuperAdminBankSampahViewSet,
    TeamDemoteView,
    TeamMemberView,
    TeamPrimaryChangeView,
    TeamTransferView,
    TeamView,
)
from apps.jadwal.views import JadwalKegiatanViewSet
from apps.ledger.views import (
    ActivityHistoryView,
    DraftPencairanViewSet,
    PencairanViewSet,
    TransaksiViewSet,
)

# ponytail: views are imported from their canonical bounded-context homes;
# routes and names are frozen so this compose is behavior-neutral.
from apps.nasabah.home import (
    NasabahBalanceView,
    NasabahBankView,
    NasabahHistoryExportPdfView,
    NasabahHistoryView,
    NasabahHomeView,
    NasabahTransactionDetailView,
)
from apps.nasabah.profile import NasabahProfileView
from apps.nasabah.views import NasabahSelfView, NasabahViewSet, RegisterNasabahView, SaldoView
from apps.notification.views import (
    DeviceTokenView,
    NotificationClearView,
    NotificationReadView,
    NotificationView,
    WATemplateView,
)
from apps.reporting.views import (
    DashboardOperationalTrendsView,
    DashboardRecentTransactionsView,
    DashboardStatsView,
    DashboardWasteCategoriesView,
)
from apps.waste_catalog.views import HargaPerbandinganView, JenisSampahViewSet

router = DefaultRouter(trailing_slash=False)
router.register("pengumuman", PengumumanViewSet, basename="pengumuman")
router.register("nasabah", NasabahViewSet, basename="nasabah")
router.register("jenis-sampah", JenisSampahViewSet, basename="jenis-sampah")
router.register("jadwal", JadwalKegiatanViewSet, basename="jadwal")
router.register("transaksi", TransaksiViewSet, basename="transaksi")
router.register("pencairan", PencairanViewSet, basename="pencairan")
router.register("draft-pencairan", DraftPencairanViewSet, basename="draft-pencairan")
router.register(
    "superadmin/bank-sampah", SuperAdminBankSampahViewSet, basename="superadmin-bank-sampah"
)

urlpatterns = [
    path("notifications/", NotificationView.as_view(), name="notifications"),
    path("notifications/clear/", NotificationClearView.as_view(), name="notifications-clear"),
    path("notifications/<int:pk>/read/", NotificationReadView.as_view(), name="notification-read"),
    path("device-tokens/", DeviceTokenView.as_view(), name="device-tokens"),
    path("aktivitas", ActivityHistoryView.as_view(), name="activity-history"),
    path("nasabah/me/beranda", NasabahHomeView.as_view(), name="nasabah-home"),
    path("nasabah/me/saldo", NasabahBalanceView.as_view(), name="nasabah-own-balance"),
    path("nasabah/me/bank-sampah", NasabahBankView.as_view(), name="nasabah-own-bank"),
    path("nasabah/me/riwayat", NasabahHistoryView.as_view(), name="nasabah-own-history"),
    path(
        "nasabah/me/riwayat/export-pdf",
        NasabahHistoryExportPdfView.as_view(),
        name="nasabah-own-history-export-pdf",
    ),
    path(
        "nasabah/me/riwayat/<uuid:pk>",
        NasabahTransactionDetailView.as_view(),
        name="nasabah-own-transaction-detail",
    ),
    path(
        "nasabah/me/pengumuman/beranda",
        NasabahPengumumanBerandaView.as_view(),
        name="nasabah-pengumuman-beranda",
    ),
    path("nasabah/me/pengumuman", NasabahPengumumanListView.as_view(), name="nasabah-pengumuman"),
    path(
        "nasabah/me/pengumuman/<uuid:pk>",
        NasabahPengumumanDetailView.as_view(),
        name="nasabah-pengumuman-detail",
    ),
    path(
        "nasabah/me/pengumuman/<uuid:pk>/baca",
        NasabahPengumumanBacaView.as_view(),
        name="nasabah-pengumuman-baca",
    ),
    path("nasabah/me/profil", NasabahProfileView.as_view(), name="nasabah-own-profile"),
    path("auth/google", GoogleAuthView.as_view(), name="auth-google"),
    path("auth/login", PasswordLoginView.as_view(), name="auth-login"),
    path("auth/google/register", GoogleRegistrationView.as_view(), name="auth-google-register"),
    path("auth/google/start", GoogleOAuthStartView.as_view(), name="auth-google-start"),
    path("auth/google/callback", GoogleOAuthCallbackView.as_view(), name="auth-google-callback"),
    path("auth/refresh", RefreshTokenView.as_view(), name="auth-refresh"),
    path("auth/switch-role", SwitchRoleView.as_view(), name="auth-switch-role"),
    path("auth/logout", LogoutView.as_view(), name="auth-logout"),
    path("auth/me", AuthMeView.as_view(), name="auth-me"),
    path("onboarding/profile", CompleteProfileView.as_view(), name="onboarding-profile"),
    path("onboarding/role", RoleChangeView.as_view(), name="onboarding-role"),
    path(
        "onboarding/discard-registration",
        DiscardRegistrationView.as_view(),
        name="onboarding-discard-registration",
    ),
    path("onboarding/bank-sampah", RegisterBankSampahView.as_view(), name="onboarding-bank-sampah"),
    path("onboarding/nasabah", RegisterNasabahView.as_view(), name="onboarding-nasabah"),
    path("invites/accept", AcceptInviteView.as_view(), name="invite-accept"),
    path("invites/preview", PreviewInviteView.as_view(), name="invite-preview"),
    path("bank-sampah/invite/join", AcceptInviteView.as_view(), name="bank-sampah-invite-join"),
    path("bank-sampah/me", BankSampahMeView.as_view(), name="bank-sampah-me"),
    path(
        "bank-sampah/cari-tempat",
        CariTempatView.as_view(),
        name="bank-sampah-cari-tempat",
    ),
    path(
        "bank-sampah/resolve-koordinat",
        ResolveKoordinatView.as_view(),
        name="bank-sampah-resolve-koordinat",
    ),
    # Before "bank-sampah" directory: "harga-perbandingan" must not be eaten
    # by that (or any future <pk>) path — top-down matching (PIL-309).
    path(
        "bank-sampah/harga-perbandingan",
        HargaPerbandinganView.as_view(),
        name="bank-sampah-harga-perbandingan",
    ),
    path("bank-sampah", BankSampahDirectoryView.as_view(), name="bank-sampah-directory"),
    path("bank-sampah/<uuid:pk>", BankSampahDetailView.as_view(), name="bank-sampah-detail"),
    path("team", TeamView.as_view(), name="team"),
    path("team/<uuid:pk>", TeamMemberView.as_view(), name="team-member"),
    path("team/transfer", TeamTransferView.as_view(), name="team-transfer"),
    path("team/promote", TeamPrimaryChangeView.as_view(), name="team-promote"),
    path("team/demote", TeamDemoteView.as_view(), name="team-demote"),
    path("team/invite", GenerateInviteView.as_view(), name="team-invite"),
    path("nasabah/me", NasabahSelfView.as_view(), name="nasabah-me"),
    path("nasabah/<uuid:pk>/saldo", SaldoView.as_view(), name="nasabah-saldo"),
    path("dashboard/stats", DashboardStatsView.as_view(), name="dashboard-stats"),
    path(
        "dashboard/operational-trends",
        DashboardOperationalTrendsView.as_view(),
        name="dashboard-operational-trends",
    ),
    path(
        "dashboard/waste-categories",
        DashboardWasteCategoriesView.as_view(),
        name="dashboard-waste-categories",
    ),
    path(
        "dashboard/recent-transactions",
        DashboardRecentTransactionsView.as_view(),
        name="dashboard-recent",
    ),
    path("pengaturan/wa-template", WATemplateView.as_view(), name="wa-template"),
    path("", include(router.urls)),
]
