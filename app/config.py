from urllib.parse import urlsplit

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = ""
    jwt_secret: str = "dev-only-change-me"
    kyc_id_key: str = ""

    app_base_url: str = "http://127.0.0.1:8000"
    web_base_url: str = "http://localhost:3000"

    hepaid_base_url: str = "https://hepaid-be-dev-14573850302.europe-west1.run.app/v1"
    hepaid_secret_key: str = ""
    hepaid_webhook_secret: str = ""

    paystack_base_url: str = "https://api.paystack.co"
    paystack_secret_key: str = ""

    dojah_base_url: str = "https://sandbox.dojah.io"
    dojah_app_id: str = ""
    dojah_secret_key: str = ""

    smtp_host: str = "smtp.zeptomail.com"
    smtp_port: int = 465
    smtp_user: str = "emailapikey"
    smtp_password: str = ""
    mail_from: str = "PaySplit <no-reply@talentnation.ai>"

    admin_email: str = "admin@talentnation.ai"
    admin_password: str = ""

    @model_validator(mode="after")
    def validate_deployment_urls(self) -> "Settings":
        for name in ("app_base_url", "web_base_url"):
            value = getattr(self, name)
            parsed = urlsplit(value)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"{name.upper()} must be an HTTP(S) origin without a path.")
            setattr(self, name, value.rstrip("/"))

        if self.app_base_url.startswith("https://"):
            if not self.web_base_url.startswith("https://"):
                raise ValueError("WEB_BASE_URL must use HTTPS when APP_BASE_URL does.")
            if len(self.jwt_secret) < 32 or self.jwt_secret == "dev-only-change-me":
                raise ValueError("Set a unique JWT_SECRET with at least 32 characters for deployment.")
        return self


settings = Settings()
