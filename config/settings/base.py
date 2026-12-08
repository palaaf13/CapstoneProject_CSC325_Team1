"""
Settings shared by every environment.

Environment-specific modules (dev.py, prod.py) import * from here and override.
Never put a secret or a connection string in this file — read it from the
environment via django-environ.
"""

from pathlib import Path

import environ

# config/settings/base.py -> config/settings -> config -> repo root
BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

# --------------------------------------------------------------------------
# Core
# --------------------------------------------------------------------------
# `or` (not just a default) so a blank SECRET_KEY= line in .env still boots.
SECRET_KEY = env.str("SECRET_KEY", default="") or "django-insecure-dev-only-change-me"
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

# Who may register. Empty (the default) means any email address; every new
# account still confirms its address by email before it can sign in. To limit
# sign-up to a school again, list its domains, e.g. ALLOWED_EMAIL_DOMAINS=farmingdale.edu
ALLOWED_EMAIL_DOMAINS = [
    d.strip().casefold() for d in env.list("ALLOWED_EMAIL_DOMAINS", default=[]) if d.strip()
]

# Where @login_required sends a signed-out visitor. Django's default
# (/accounts/login/) does not exist here.
LOGIN_URL = "login"

# --------------------------------------------------------------------------
# Rambo, the AI assistant (apps.assistant)
# --------------------------------------------------------------------------
# No key means no AI: Rambo answers with plain RamHub search results instead.
# The key lives in Vercel's environment and in GitHub Secrets, never here.
ANTHROPIC_API_KEY = env.str("ANTHROPIC_API_KEY", default="")
RAMBO_MODEL = env.str("RAMBO_MODEL", default="claude-haiku-5-5")
RAMBO_ENABLED = env.bool("RAMBO_ENABLED", default=True)
# Seconds per API call. A question can take a few calls (look something up,
# then answer), and the SDK retries once on a timeout or 5xx.
AI_TIMEOUT_SECONDS = env.float("AI_TIMEOUT_SECONDS", default=20.0)
# Questions one student can ask per hour. Every answer costs money.
RAMBO_HOURLY_LIMIT = env.int("RAMBO_HOURLY_LIMIT", default=30)

# --------------------------------------------------------------------------
# Email
# --------------------------------------------------------------------------
MAILERS = {
    "default": {
        "BACKEND": env.str(
            "EMAIL_BACKEND",
            default="django.core.mail.backends.smtp.EmailBackend",
        ),
        "OPTIONS": {
            "host": env.str("EMAIL_HOST", default=""),
            "port": env.int("EMAIL_PORT", default=587),
            "username": env.str("EMAIL_HOST_USER", default=""),
            "password": env.str("EMAIL_HOST_PASSWORD", default=""),
            "use_tls": env.bool("EMAIL_USE_TLS", default=True),
        },
    }
}


def sender_address(value: str) -> str:
    """The From address, with the angle brackets put back if they were left out.

    "RamHub ramhub@example.com" is a common way to mistype "RamHub
    <ramhub@example.com>", and the SMTP backend rejects it, which broke
    sign-up in production. Anything else is passed through unchanged.
    """
    import re

    value = value.strip()
    match = re.fullmatch(r"(?P<name>[^<>@]*\S)\s+(?P<addr>[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+)", value)
    if "<" not in value and match:
        return f"{match['name']} <{match['addr']}>"
    return value


DEFAULT_FROM_EMAIL = sender_address(
    env.str("DEFAULT_FROM_EMAIL", default="RamHub <noreply@localhost>")
)

# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------
INSTALLED_APPS = [
    # Must be installed so its makemigrations/migrate overrides (which use the
    # MongoDB-aware MigrationAutodetector) take effect.
    "django_mongodb_backend",
    # Subclassed to use ObjectIdAutoField — see config/mongo_apps.py.
    "config.mongo_apps.MongoAdminConfig",
    "config.mongo_apps.MongoAuthConfig",
    "config.mongo_apps.MongoContentTypesConfig",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third party
    "rest_framework",
    # RamHub
    "apps.accounts",
    "apps.catalog",
    "apps.ratings",
    "apps.community",
    "apps.campus",
    "apps.saved",
    "apps.assistant",
    "apps.moderation",
    "apps.notifications",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.navigation",
                "config.ticker.ticker",
                "apps.notifications.context_processors.notification_count",
            ],
        },
    },
]

# --------------------------------------------------------------------------
# Database — MongoDB via django-mongodb-backend
# --------------------------------------------------------------------------
# In django-mongodb-backend 6.1 the whole connection string is the HOST value.
# (The parse_uri() helper that older tutorials use was removed — do not add it.)
DATABASES = {
    "default": {
        "ENGINE": "django_mongodb_backend",
        "HOST": env.str("MONGODB_URI"),
        "NAME": env.str("MONGODB_NAME", default="ramhub"),
    }
}

# Keeps embedded models (which have no collection of their own) out of migrate
# and dumpdata.
DATABASE_ROUTERS = ["django_mongodb_backend.routers.MongoRouter"]

# MongoDB has no AutoField. Every model gets an ObjectId primary key.
DEFAULT_AUTO_FIELD = "django_mongodb_backend.fields.ObjectIdAutoField"

# Django's own admin/auth/contenttypes migrations hardcode AutoField, and
# post_migrate rebuilds those models from the migration files rather than from
# config/mongo_apps.py. Regenerated copies live in mongo_migrations/ — see the
# docstring there before touching this.
MIGRATION_MODULES = {
    "admin": "mongo_migrations.admin",
    "auth": "mongo_migrations.auth",
    "contenttypes": "mongo_migrations.contenttypes",
}

# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --------------------------------------------------------------------------
# Django REST Framework
# --------------------------------------------------------------------------
REST_FRAMEWORK = {
    # Locked down by default; a view must opt out deliberately.
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 25,
}

# --------------------------------------------------------------------------
# I18N / static
# --------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True

# -- Notes attachments (apps/community/attachments.py) ------------------------
# Files are stored in MongoDB: the app is serverless and has no disk. Atlas's
# free tier holds 512 MB in all, so the limits below are deliberately tight.
# Vercel refuses any request over 4.5 MB, so one upload must stay under that.
MB = 1024 * 1024
NOTES_MAX_FILE_BYTES = env.int("NOTES_MAX_FILE_BYTES", default=4 * MB)
NOTES_MAX_REQUEST_BYTES = env.int("NOTES_MAX_REQUEST_BYTES", default=4 * MB)
NOTES_MAX_FILES_PER_POST = env.int("NOTES_MAX_FILES_PER_POST", default=5)
NOTES_USER_QUOTA_BYTES = env.int("NOTES_USER_QUOTA_BYTES", default=25 * MB)
NOTES_DAILY_UPLOAD_LIMIT = env.int("NOTES_DAILY_UPLOAD_LIMIT", default=15)
# Keep uploads in memory (never a temp file), and refuse a request carrying
# more files than one post could ever take.
FILE_UPLOAD_MAX_MEMORY_SIZE = NOTES_MAX_REQUEST_BYTES + MB
DATA_UPLOAD_MAX_NUMBER_FILES = NOTES_MAX_FILES_PER_POST
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
