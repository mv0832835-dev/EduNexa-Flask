"""EduNexa Configuration Module — Supports SQLite (dev) and PostgreSQL (prod)."""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


class Config:
    APP_NAME = "EduNexa"
    APP_TAGLINE = "Education for Next Generation"
    INSTITUTION_DEFAULT = "Government Polytechnic, Vijayawada"
    INSTITUTION_CODE_DEFAULT = "AP-POLY-001"

    SECRET_KEY = os.environ.get("EDUNEXA_SECRET_KEY", "edunexa-dev-secret-change-in-production-2026")
    # Biometric template encryption secret (separate in production!)
    BIOMETRIC_KEY = os.environ.get("EDUNEXA_BIOMETRIC_KEY", SECRET_KEY + "::biometric-vault")

    # Database: SQLite default; set DATABASE_URL=postgresql://user:pass@host:5432/edunexa for production
    DATABASE_DIR = BASE_DIR / "database"
    SQLITE_PATH = Path(os.environ.get("EDUNEXA_DB_PATH", str(DATABASE_DIR / "edunexa.db")))
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    BACKUP_DIR = DATABASE_DIR / "backups"
    BIOMETRIC_DIR = DATABASE_DIR / "biometrics"
    UPLOAD_DIR = BASE_DIR / "static" / "uploads"
    REPORTS_DIR = BASE_DIR / "reports"

    # Firebase Authentication (Email/Password) — optional, enabled when all 4 vars are set
    FIREBASE_API_KEY = os.environ.get("FIREBASE_API_KEY", "").strip()
    FIREBASE_AUTH_DOMAIN = os.environ.get("FIREBASE_AUTH_DOMAIN", "").strip()
    FIREBASE_PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
    FIREBASE_APP_ID = os.environ.get("FIREBASE_APP_ID", "").strip()
    FIREBASE_AUTO_REGISTER_STUDENTS = os.environ.get("FIREBASE_AUTO_REGISTER_STUDENTS", "0") == "1"

    # Payment Gateway & Dynamic UPI QR Configuration (secrets stay strictly server-side!)
    PAYMENT_GATEWAY_PROVIDER = os.environ.get("PAYMENT_GATEWAY_PROVIDER", "auto").strip().lower()
    RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "").strip()
    PAYMENT_WEBHOOK_SECRET = os.environ.get("PAYMENT_WEBHOOK_SECRET", "").strip()
    UPI_MERCHANT_VPA = os.environ.get("UPI_MERCHANT_VPA", "").strip()
    UPI_MERCHANT_NAME = os.environ.get("UPI_MERCHANT_NAME", "EduNexa Institution").strip()
    PAYMENT_QR_EXPIRY_MINUTES = int(os.environ.get("PAYMENT_QR_EXPIRY_MINUTES", "15"))

    @classmethod
    def razorpay_enabled(cls) -> bool:
        return bool(cls.RAZORPAY_KEY_ID and cls.RAZORPAY_KEY_SECRET)

    @classmethod
    def gateway_webhook_enabled(cls) -> bool:
        return bool(cls.RAZORPAY_WEBHOOK_SECRET or cls.PAYMENT_WEBHOOK_SECRET)

    @classmethod
    def active_payment_provider(cls) -> str:
        if cls.PAYMENT_GATEWAY_PROVIDER == "razorpay" and cls.razorpay_enabled():
            return "razorpay"
        if cls.PAYMENT_GATEWAY_PROVIDER == "upi_webhook":
            return "upi_webhook"
        if cls.razorpay_enabled():
            return "razorpay"
        return "upi_webhook"

    @classmethod
    def firebase_enabled(cls) -> bool:
        return bool(cls.FIREBASE_API_KEY and cls.FIREBASE_AUTH_DOMAIN and cls.FIREBASE_PROJECT_ID and cls.FIREBASE_APP_ID)

    @classmethod
    def firebase_web_config(cls) -> dict | None:
        if not cls.firebase_enabled():
            return None
        return {
            "apiKey": cls.FIREBASE_API_KEY,
            "authDomain": cls.FIREBASE_AUTH_DOMAIN,
            "projectId": cls.FIREBASE_PROJECT_ID,
            "appId": cls.FIREBASE_APP_ID,
        }

    # Security / Session
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("EDUNEXA_HTTPS", "0") == "1"
    PERMANENT_SESSION_LIFETIME_HOURS = int(os.environ.get("EDUNEXA_SESSION_HOURS", "8"))
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB upload limit

    # Attendance / AI defaults
    DEFAULT_ATTENDANCE_THRESHOLD = float(os.environ.get("EDUNEXA_ATTENDANCE_THRESHOLD", "75"))
    # LBPH lower distance = better match; convert to confidence % carefully.
    # Require >= 68% confidence AND distance <= 72 for verified suggestion; still offer manual verification.
    FACE_AUTO_THRESHOLD_DISTANCE = float(os.environ.get("EDUNEXA_FACE_MAX_DIST", "68.0"))
    FACE_SUGGEST_MAX_DISTANCE = float(os.environ.get("EDUNEXA_FACE_SUGGEST_DIST", "92.0"))
    ALLOW_DEMO_CREDENTIALS_HINT = os.environ.get("EDUNEXA_DEMO_HINTS", "0") == "1"

    # Pagination
    DEFAULT_PAGE_SIZE = 15

    # Ensure required runtime directories exist
    @classmethod
    def ensure_dirs(cls):
        for path in (
            cls.DATABASE_DIR,
            cls.BACKUP_DIR,
            cls.BIOMETRIC_DIR,
            cls.UPLOAD_DIR,
            cls.REPORTS_DIR,
        ):
            path.mkdir(parents=True, exist_ok=True)
