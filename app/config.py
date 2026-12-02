import os
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", "")
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    FERNET_KEYS = os.environ.get("FERNET_KEYS", "")

    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://localhost:5000")   # used for links in emails/CLI
    TIMEZONE = "Asia/Kolkata"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)      # absolute session length (user_sessions.expires_at)

    # Email: console (dev log) | memory (tests) | smtp
    MAIL_BACKEND = os.environ.get("MAIL_BACKEND", "console")
    MAIL_FROM = os.environ.get("MAIL_FROM", "Fynity Portal <no-reply@fynityinnovations.com>")
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_USE_TLS = os.environ.get("MAIL_USE_TLS", "true").lower() == "true"

    # File storage: local (dev) | s3 (AWS S3 / Cloudflare R2 — private bucket)
    STORAGE_BACKEND = os.environ.get("STORAGE_BACKEND", "local")
    STORAGE_LOCAL_DIR = os.environ.get("STORAGE_LOCAL_DIR",
                                       os.path.join(os.path.dirname(os.path.dirname(__file__)), "instance", "uploads"))
    S3_BUCKET = os.environ.get("S3_BUCKET", "")
    S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")      # R2: https://<account>.r2.cloudflarestorage.com
    S3_REGION = os.environ.get("S3_REGION", "auto")
    S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "")
    S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "")

    RATELIMIT_STORAGE_URI = os.environ.get("REDIS_URL", "memory://")
    RATELIMIT_HEADERS_ENABLED = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    WTF_CSRF_TIME_LIMIT = None
    # People-facing forms (registration links, trainer forms, student registration) accept only these email domains.
    # Comma-separated; empty = any domain.
    ALLOWED_EMAIL_DOMAINS = os.environ.get("ALLOWED_EMAIL_DOMAINS", "gmail.com")
    DRIVE_MAX_MB = int(os.environ.get("DRIVE_MAX_MB", "200"))   # largest single file in the Drive
    MAX_CONTENT_LENGTH = (int(os.environ.get("DRIVE_MAX_MB", "200")) + 10) * 1024 * 1024  # each form checks its own limit


class DevelopmentConfig(Config):
    DEBUG = True


class TestingConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL", "")
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "test-secret"
    MAIL_BACKEND = "memory"
    CERT_SEND_SYNC = True               # send certificate batches inline (no background thread)
    ALLOWED_EMAIL_DOMAINS = ""          # tests use example.com; the gmail-only rule has its own tests
    RATELIMIT_ENABLED = False
    RATELIMIT_STORAGE_URI = "memory://"
    SERVER_NAME = "portal.test"
    STORAGE_BACKEND = "local"
    STORAGE_LOCAL_DIR = "/tmp/fynity-test-uploads"
    # Fixed throwaway key so tests never depend on .env
    FERNET_KEYS = "dGVzdC1rZXktZm9yLXVuaXQtdGVzdHMtb25seS0wMDA="


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"


CONFIGS = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}
