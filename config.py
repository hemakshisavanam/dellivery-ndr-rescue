import os
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


def _normalize_db_url(url: str | None) -> str:
    if not url:
        return f"sqlite:///{os.path.join(BASE_DIR, 'delivery_ndr_rescue.db')}"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-in-production")
    SQLALCHEMY_DATABASE_URI = _normalize_db_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # Session & security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV") == "production"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600

    # TMS Sandbox
    TMS_BASE_URL = os.environ.get(
        "TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
    ).rstrip("/")
    TMS_API_KEY = os.environ.get("TMS_API_KEY", "")
    TMS_RATE_LIMIT_RPM = int(os.environ.get("TMS_RATE_LIMIT_RPM", "30"))
    TMS_TIMEOUT_SECONDS = float(os.environ.get("TMS_TIMEOUT_SECONDS", "15"))
    TMS_MAX_RETRIES = int(os.environ.get("TMS_MAX_RETRIES", "3"))
    TMS_MOCK_MODE = os.environ.get("TMS_MOCK_MODE", "false").lower() == "true"

    # AI Provider
    LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "gemini")
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")

    # Cost model (INR)
    ESTIMATED_AI_COST_PER_MSG = float(
        os.environ.get("ESTIMATED_AI_COST_PER_MSG", "0.15")
    )
    ESTIMATED_CHANNEL_COST_PER_MSG = float(
        os.environ.get("ESTIMATED_CHANNEL_COST_PER_MSG", "0.45")
    )
    RTO_LOSS_MIN_INR = float(os.environ.get("RTO_LOSS_MIN_INR", "150"))
    RTO_LOSS_MAX_INR = float(os.environ.get("RTO_LOSS_MAX_INR", "200"))

    # Dataset paths (read-only official files)
    DATASET_DIR = os.path.join(BASE_DIR, "data_raw")
    NDR_DATASET_PATH = os.path.join(DATASET_DIR, "ndr_events.jsonl")
    EVAL_DATASET_PATH = os.path.join(DATASET_DIR, "sample_conversations.jsonl")

    # Default admin bootstrap
    DEFAULT_ADMIN_EMAIL = os.environ.get("DEFAULT_ADMIN_EMAIL", "ops@dellivery.local")
    DEFAULT_ADMIN_PASSWORD = os.environ.get("DEFAULT_ADMIN_PASSWORD", "ChangeMe123!")

    # Optional Live Demo / Evaluator account (never hardcoded; enabled only when both env vars are set)
    DEMO_EVALUATOR_EMAIL = os.environ.get("DEMO_EVALUATOR_EMAIL", "").strip().lower()
    DEMO_EVALUATOR_PASSWORD = os.environ.get("DEMO_EVALUATOR_PASSWORD", "")

    # Operational policies (from client_brief.md & kickoff_transcript.md)
    ALLOWED_SLOTS = ("morning", "afternoon", "evening")
    MAX_RESCHEDULE_DAYS_AHEAD = 3
    MAX_REMINDERS = 1
    ALLOWED_LANGUAGES = ("en", "hi", "hinglish", "ta")


class TestingConfig(Config):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    TMS_MOCK_MODE = True
    TMS_RATE_LIMIT_RPM = 600
    SESSION_COOKIE_SECURE = False
    GEMINI_API_KEY = ""
