from pydantic_settings import BaseSettings
from pydantic import ConfigDict, Field, field_validator, model_validator

class Settings(BaseSettings):
    app_name: str = "AsvaTech API"
    app_env: str = "development"
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173,https://asva-tech-site.vercel.app,https://asva-tech-site.netlify.app,https://asvatech.in,https://www.asvatech.in"
    auth_secret: str = "asvatech-dev-secret-change-in-prod"
    token_ttl_seconds: int = 604800
    expose_dev_otp: bool = True
    database_url: str = "sqlite:///./app/asvatech.sqlite3"
    inquiry_rate_limit_per_minute: int = Field(default=5, ge=1, le=1000)
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    inquiry_notification_emails: str = ""
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = ""
    model_config = ConfigDict(env_file=".env", extra="ignore")

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value):
        if not isinstance(value, str):
            return value
        value = value.strip()
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value.removeprefix("postgres://")
        if value.startswith("postgresql://"):
            return "postgresql+psycopg://" + value.removeprefix("postgresql://")
        return value

    @model_validator(mode="after")
    def require_persistent_database_in_production(self):
        if self.app_env.strip().lower() in {"prod", "production"} and not self.database_url.startswith("postgresql+"):
            raise ValueError("DATABASE_URL must use PostgreSQL in production; SQLite storage may be ephemeral")
        return self

settings = Settings()
