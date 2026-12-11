import logging
import os
from datetime import timedelta
from pathlib import Path

from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured
from django.utils.crypto import get_random_string
from dotenv import load_dotenv

from shared_kernel.http_headers import HEADER_PERMINTAAN_KUSTOM, HEADER_RESPONS_TEREKSPOS

load_dotenv()

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() == "true"
# The fallback exists only so local test runs without a `.env` (no DB either)
# start at all. Never used by staging/production, which set DJANGO_SECRET_KEY.
# Deliberately not a secret-shaped literal (nothing else detects the old
# "django-insecure" marker; SonarCloud secrets:S6687 flags any such string in
# source). See README: generating a production key and where to store it.
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
if not SECRET_KEY and not DEBUG:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set to a strong unique value outside local development."
    )
if not SECRET_KEY:
    # Dev-only fallback, generated per-process: no literal in source, so
    # SonarCloud secrets:S6687 has nothing to flag. Local dev only — sessions
    # reset on restart, which is fine for a throwaway key.
    SECRET_KEY = get_random_string(50)
ALLOWED_HOSTS = [
    host.strip() for host in os.getenv("DJANGO_ALLOWED_HOSTS", "*").split(",") if host.strip()
]
PILAH_PUBLIC_APP_URL = os.getenv("PILAH_PUBLIC_APP_URL", "")
PILAH_WEB_ORIGIN = os.getenv("PILAH_WEB_ORIGIN", "")
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CSRF_TRUSTED_ORIGINS", PILAH_PUBLIC_APP_URL).split(",")
    if origin.strip()
]
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
SECURE_REFERRER_POLICY = os.getenv("SECURE_REFERRER_POLICY", "strict-origin-when-cross-origin")
SECURE_CROSS_ORIGIN_OPENER_POLICY = os.getenv(
    "SECURE_CROSS_ORIGIN_OPENER_POLICY", "same-origin-allow-popups"
)
# Cloud Run and Fly only serve HTTPS. 30 days, no includeSubDomains/preload: the API sits
# on shared *.run.app / *.fly.dev hosts. Set SECURE_HSTS_SECONDS=0 to switch it off.
SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "0" if DEBUG else "2592000"))

# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "storages",
    "rest_framework_simplejwt.token_blacklist",
    "api",
]

# CI-only: enables `manage.py lintmigrations` (the safety lint job). The
# package is installed only in that job, so gate the app registration on
# the same env var the job sets — keeps prod images free of it.
if os.getenv("MIGRATION_LINTER") == "1":
    INSTALLED_APPS += ["django_migration_linter"]

MIDDLEWARE = [
    # Paling luar dari semuanya: id permintaan harus sudah ada saat middleware
    # lain mencatat log, dan respons yang dibuat tanpa mencapai view
    # (preflight CORS, pengalihan HTTPS) pun harus membawanya.
    "shared_kernel.request_id.RequestIdMiddleware",
    # Paling luar, supaya SETIAP respons membawa header — termasuk yang dibuat
    # middleware di bawahnya tanpa pernah mencapai view: preflight CORS,
    # pengalihan 301 ke HTTPS oleh SecurityMiddleware, berkas statis WhiteNoise,
    # dan 400 untuk Host yang tidak diizinkan. Di posisi terakhir, middleware
    # ini tidak pernah dijalankan untuk respons-respons itu.
    #
    # Posisi ini tidak mengganggu pemilihan kebijakan: kebijakannya dipilih
    # setelah `get_response(request)` kembali, jadi tipe konten respons dan
    # penanda nonce dari view sudah ada saat dibaca. Yang menentukan bukan
    # urutan di daftar ini, melainkan fase tempat kebijakan dibaca.
    "shared_kernel.csp.CspMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
if os.getenv("PILAH_BURST_TELEMETRY", "false").lower() == "true":
    MIDDLEWARE.insert(0, "shared_kernel.burst_telemetry.BurstTelemetryMiddleware")

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database
# https://docs.djangoproject.com/en/6.0/ref/settings/#databases

DATABASES = {
    "default": {
        "ENGINE": os.getenv("DB_ENGINE", "django.db.backends.sqlite3"),
        "NAME": os.getenv("DB_NAME", BASE_DIR / "db.sqlite3"),
        "USER": os.getenv("DB_USER", ""),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", ""),
        "PORT": os.getenv("DB_PORT", ""),
        "CONN_MAX_AGE": int(os.getenv("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            option: os.environ[variable]
            for option, variable in (
                ("sslmode", "DB_SSLMODE"),
                ("channel_binding", "DB_CHANNEL_BINDING"),
            )
            if variable in os.environ
        },
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    },
    "auth_rate_limit": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "auth_rate_limit_cache",
    },
    "geocoding": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "geocoding_cache",
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
}


# Password validation
# https://docs.djangoproject.com/en/6.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# Internationalization
# https://docs.djangoproject.com/en/6.0/topics/i18n/

LANGUAGE_CODE = "id"

TIME_ZONE = "Asia/Jakarta"

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.0/howto/static-files/

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
SERVE_MEDIA = os.getenv("DJANGO_SERVE_MEDIA", str(DEBUG)).lower() == "true"
MEDIA_SIGNED_URL_MAX_AGE = int(os.getenv("MEDIA_SIGNED_URL_MAX_AGE", "600"))
GS_BUCKET_NAME = os.getenv("GS_BUCKET_NAME", "")
GS_LOCATION = os.getenv("GS_LOCATION", "media")
GS_DEFAULT_ACL = None
GS_QUERYSTRING_AUTH = os.getenv("GS_QUERYSTRING_AUTH", "true").lower() == "true"
GS_IAM_SIGN_BLOB = os.getenv("GS_IAM_SIGN_BLOB", "false").lower() == "true"
GS_SA_EMAIL = os.getenv("GS_SA_EMAIL", "")

STORAGES = {
    "default": {
        "BACKEND": "storages.backends.gcloud.GoogleCloudStorage",
    }
    if GS_BUCKET_NAME
    else {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "api.User"
AUTHENTICATION_BACKENDS = ("apps.authentication.backends.AllowlistedSuperadminBackend",)

# Browsable API hanya untuk pengembangan. Tanpa ini bawaan DRF menyertakan
# BrowsableAPIRenderer, sehingga setiap endpoint membalas dokumen HTML begitu
# klien mengirim `Accept: text/html` — permukaan yang tidak dipakai klien
# Flutter dan yang memaksa kebijakan CSP jauh lebih longgar untuk seluruh API.
_RENDERER = ["rest_framework.renderers.JSONRenderer"]
if DEBUG:
    _RENDERER.append("rest_framework.renderers.BrowsableAPIRenderer")

LOOKUP_THROTTLE_RATE = "20/min"
INVITE_PREVIEW_THROTTLE_RATE = "20/min"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": tuple(_RENDERER),
    "DEFAULT_AUTHENTICATION_CLASSES": ("shared_kernel.authentication.RoleJWTAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_PAGINATION_CLASS": "shared_kernel.pagination.StandardPagination",
    "PAGE_SIZE": 20,
    "EXCEPTION_HANDLER": "shared_kernel.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Scoped rates: keys are the throttle scope of the views declaring one.
    # statement_pdf = the riwayat statement render (CPU-heavy; see
    # apps.nasabah.home.NasabahHistoryExportPdfView).
    # Cloud Run appends the client and two proxy addresses to XFF; this count
    # makes DRF select the client while ignoring any caller-supplied prefix.
    "NUM_PROXIES": 3,
    "DEFAULT_THROTTLE_RATES": {
        "statement_pdf": "10/min",
        "password_login": "5/min",
        "resolve_koordinat": LOOKUP_THROTTLE_RATE,
        "cari_tempat": LOOKUP_THROTTLE_RATE,
        "switch_role": "10/min",
        "invite_preview": INVITE_PREVIEW_THROTTLE_RATE,
    },
}

# Swagger UI is served from a public CDN. drf-spectacular defaults both of
# these to `swagger-ui-dist@latest`, a URL whose contents change without
# notice, so the version is pinned here. 5.35.0 is what `@latest` resolved to
# on 16 November 2026, which keeps the page byte-identical to what it served
# before the pin.
SWAGGER_UI_VERSION = "5.35.0"
SWAGGER_UI_DIST = f"https://cdn.jsdelivr.net/npm/swagger-ui-dist@{SWAGGER_UI_VERSION}"

# sha384 of the three files, keyed by the version they were computed from, and
# passed to the template so the browser refuses anything else. The hashes are
# keyed rather than listed so that raising SWAGGER_UI_VERSION without adding
# its entry is a KeyError the moment settings load, in manage.py and in every
# test, instead of a blank docs page nothing else notices:
#   curl -s $SWAGGER_UI_DIST/<file> | openssl dgst -sha384 -binary | base64
_SWAGGER_UI_SRI_BY_VERSION = {
    "5.35.0": {
        "css": "sha384-WlYgdmXYOOBWL5apwjDEZwN+U3HmXSSu5R6V5aGxEcf7z+KuRNwBhoxKVN1i3D5I",
        "bundle": "sha384-gjRm0bEPMeTmMh5jT2cHccIwCUZSTd8YC+j0d0sXw0MdGEfScduGpSyF3ZSSLkX9",
        "standalone": "sha384-My2aDM4r2Mbm3ybHcubKm9O9U8FEjvF/O5nGvE9YK5dzqOTbWEKa79RPJ1krdMaF",
    },
}
SWAGGER_UI_SRI = _SWAGGER_UI_SRI_BY_VERSION[SWAGGER_UI_VERSION]

SPECTACULAR_SETTINGS = {
    "TITLE": "PILAH API",
    "DESCRIPTION": "Bank Sampah Management System API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SWAGGER_UI_DIST": SWAGGER_UI_DIST,
    "SWAGGER_UI_FAVICON_HREF": f"{SWAGGER_UI_DIST}/favicon-32x32.png",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(seconds=int(os.getenv("JWT_ACCESS_SECONDS", "86400"))),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(os.getenv("JWT_REFRESH_DAYS", "30"))),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

CORS_ALLOW_ALL_ORIGINS = os.getenv("CORS_ALLOW_ALL_ORIGINS", "true").lower() == "true"
CORS_ALLOWED_ORIGINS = [
    origin.strip() for origin in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()
]

# CORS_ALLOW_ALL_ORIGINS permits any origin but NOT arbitrary request headers:
# django-cors-headers answers the preflight with its own default list, which
# carries no custom header. Both lists below are derived from the registry in
# shared_kernel/http_headers.py so they cannot drift from the headers the
# views actually read and write.
CORS_ALLOW_HEADERS = (
    *default_headers,
    *(header.lower() for header in HEADER_PERMINTAAN_KUSTOM),
)
CORS_EXPOSE_HEADERS = HEADER_RESPONS_TEREKSPOS

# Log ke stdout, yang ditangkap Cloud Run apa adanya. Setiap baris memuat id
# permintaan (shared_kernel/request_id.py) supaya kegagalan yang dilaporkan
# aplikasi bisa dicari dari id-nya. Hanya WARNING ke atas: yang berubah di
# sini adalah format baris, bukan seberapa banyak yang dicatat. Logger Django
# bawaan tetap dipertahankan (disable_existing_loggers=False).
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "shared_kernel.request_id.RequestIdFilter"},
    },
    "formatters": {
        "dengan_id": {
            "format": "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "filters": ["request_id"],
            "formatter": "dengan_id",
        },
        # Telemetri burst sudah berupa JSON dan sengaja tidak mencatat request ID.
        "burst_timing": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout"},
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "pilah.security.role_switch": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "pilah.burst_timing": {
            "handlers": ["burst_timing"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "")
PILAH_ALLOW_FAKE_GOOGLE_TOKEN = (
    os.getenv("PILAH_ALLOW_FAKE_GOOGLE_TOKEN", "false").lower() == "true"
)
if PILAH_ALLOW_FAKE_GOOGLE_TOKEN and not DEBUG:
    raise ImproperlyConfigured("PILAH_ALLOW_FAKE_GOOGLE_TOKEN requires DJANGO_DEBUG=true")
PILAH_ENVIRONMENT = os.getenv("PILAH_ENVIRONMENT", "")
PILAH_STAGING_DB_HOST = os.getenv("PILAH_STAGING_DB_HOST", "")
PILAH_SUPERADMIN_EMAILS = tuple(
    email.strip().lower()
    for email in os.getenv("PILAH_SUPERADMIN_EMAILS", "").split(",")
    if email.strip()
)
PILAH_REVIEW_SUPERADMIN_EMAILS = tuple(
    email.strip().lower()
    for email in os.getenv("PILAH_REVIEW_SUPERADMIN_EMAILS", "").split(",")
    if email.strip()
)
PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS = tuple(
    email.strip().lower()
    for email in os.getenv("PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS", "").split(",")
    if email.strip()
)
PILAH_REVIEW_ACCOUNT_PASSWORD = os.getenv("PILAH_REVIEW_ACCOUNT_PASSWORD", "")
if set(PILAH_SUPERADMIN_EMAILS).intersection(PILAH_REVIEW_SUPERADMIN_EMAILS):
    raise ImproperlyConfigured(
        "PILAH_REVIEW_SUPERADMIN_EMAILS must not overlap PILAH_SUPERADMIN_EMAILS"
    )
if not DEBUG and not PILAH_SUPERADMIN_EMAILS:
    logging.getLogger(__name__).warning(
        "PILAH_SUPERADMIN_EMAILS is empty; all Superadmin logins will be rejected"
    )
WHATSAPP_GATEWAY_URL = os.getenv("WHATSAPP_GATEWAY_URL", "")
WHATSAPP_GATEWAY_TOKEN = os.getenv("WHATSAPP_GATEWAY_TOKEN", "")
WHATSAPP_GATEWAY_TIMEOUT = int(os.getenv("WHATSAPP_GATEWAY_TIMEOUT", "10"))
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_API_KEY_SID = os.getenv("TWILIO_API_KEY_SID", "")
TWILIO_API_KEY_SECRET = os.getenv("TWILIO_API_KEY_SECRET", "")
TWILIO_WHATSAPP_FROM = os.getenv("TWILIO_WHATSAPP_FROM", "")
TWILIO_MESSAGING_SERVICE_SID = os.getenv("TWILIO_MESSAGING_SERVICE_SID", "")
TWILIO_CONTENT_SID = os.getenv("TWILIO_CONTENT_SID", "")
