import os
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent.parent

def env(name, default=""):
    return os.getenv(name, default)

SECRET_KEY = env("DJANGO_SECRET_KEY", "unsafe-development-key")
DEBUG = env("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [x.strip() for x in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",") if x.strip()]
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "django.contrib.postgres", "rest_framework", "apps.audit", "apps.quality",
    "apps.sources", "apps.suppliers",
]
MIDDLEWARE = [
    "apps.sources.storage_guard.StorageBarrierMiddleware",
    "django.middleware.security.SecurityMiddleware", "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True, "OPTIONS": {"context_processors": ["django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
if env("POSTGRES_HOST"):
    DATABASES = {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": env("POSTGRES_DB", "masterdata"), "USER": env("POSTGRES_USER", "masterdata"), "PASSWORD": env("POSTGRES_PASSWORD", "masterdata"), "HOST": env("POSTGRES_HOST", "db"), "PORT": env("POSTGRES_PORT", "5432"), "CONN_MAX_AGE": 60}}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "ru-ru"
TIME_ZONE = "Europe/Moscow"
USE_I18N = USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {"staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"}, "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}}
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
BACKUP_ROOT = BASE_DIR / "backups"
BACKUP_ENCRYPTION_KEY = env("BACKUP_ENCRYPTION_KEY")
RESTORE_MEDIA_ROOT = BACKUP_ROOT / "restored-media"
if env("RESTORE_POSTGRES_HOST"):
    DATABASES["restore"] = {"ENGINE": "django.db.backends.postgresql", "NAME": env("RESTORE_POSTGRES_DB", "masterdata_restore"),
        "HOST": env("RESTORE_POSTGRES_HOST"), "PORT": env("RESTORE_POSTGRES_PORT", "5432"),
        "USER": env("RESTORE_POSTGRES_USER", "masterdata"), "PASSWORD": env("RESTORE_POSTGRES_PASSWORD", "masterdata")}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"
CELERY_BROKER_URL = env("REDIS_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
CELERY_TASK_SERIALIZER = CELERY_RESULT_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULE = {"refresh-eco-metrics-daily": {"task": "apps.quality.tasks.refresh_metrics", "schedule": 86400.0}}
CELERY_BEAT_SCHEDULE["archive-expired-daily"] = {"task": "apps.sources.tasks.archive_expired", "schedule": 86400.0}
REST_FRAMEWORK = {"DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"], "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"]}
DATA_VOLUME_BUDGET_BYTES = int(env("DATA_VOLUME_BUDGET_BYTES", "104857600"))
FUZZY_MATCH_THRESHOLD = float(env("FUZZY_MATCH_THRESHOLD", "0.72"))
STALE_DAYS = int(env("STALE_DAYS", "365"))
ALLOW_PRIVATE_API_SOURCES = env("ALLOW_PRIVATE_API_SOURCES", "0") == "1"
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE = not DEBUG
