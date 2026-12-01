import re
from string import Formatter
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    operator_api_key: str = ""
    operator_mode: Literal["demo", "live"] = "demo"
    merchant_name: str = Field(default="", max_length=150)
    supplier_phone_number: str = Field(default="", repr=False)
    customer_phone_number: str = Field(default="", repr=False)
    supplier_name: str = Field(default="", max_length=150)
    operator_db_path: str = ".data/operator.sqlite3"
    operator_database_url: str = Field(default="", repr=False)
    supabase_project_ref: str = ""
    bolna_api_key: str = ""
    bolna_agent_id: str = ""
    bolna_from_phone_number: str = ""
    bolna_test_phone_number: str = ""
    bolna_test_language: Literal["en", "hi", "kn"] = "hi"
    bolna_test_run_id: str = Field(default="milk-test-001", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    bolna_webhook_secret: str = ""
    bolna_webhook_url: str = ""
    openai_api_key: str = ""
    openai_model: str = "gpt-5.4-mini"
    openai_transcription_model: str = "gpt-transcribe"
    openai_speech_model: str = "gpt-realtime-2.1-mini"
    openai_speech_voice: str = "marin"
    max_audio_bytes: int = Field(default=4_000_000, ge=32_000, le=10_000_000)
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_customer_phone_numbers: str = ""
    telegram_language: Literal["en", "hi", "kn"] = "hi"
    telegram_supplier_phone_numbers: str = ""
    telegram_supplier_reminders_enabled: bool = False
    telegram_supplier_reminder_time: str = "10:00"
    telegram_supplier_reminder_timezone: str = "Asia/Kolkata"
    telegram_supplier_reminder_message: str = Field(
        default="Month-end payment reminder ({month}): please settle any outstanding balance "
        "with the shop and share your payment confirmation. If already paid, please disregard "
        "this reminder.",
        min_length=1,
        max_length=1800,
    )

    @field_validator("merchant_name", "supplier_name")
    @classmethod
    def configured_names(cls, value: str) -> str:
        return value.strip()

    @field_validator("supplier_phone_number", "customer_phone_number")
    @classmethod
    def default_supplier_phone(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
            raise ValueError("Configured contact phone numbers must use E.164 format.")
        return value

    @field_validator("operator_database_url")
    @classmethod
    def postgres_url(cls, value: str) -> str:
        value = value.strip()
        if value and not value.startswith(("postgresql://", "postgres://")):
            raise ValueError("Use a Postgres connection URL or leave blank for local SQLite.")
        return value

    @property
    def database_target(self) -> str:
        return self.operator_database_url or self.operator_db_path

    @field_validator("telegram_chat_id")
    @classmethod
    def private_owner_chat(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[1-9]\d{0,15}", value):
            raise ValueError("Use a positive numeric private Telegram chat ID.")
        return value

    @field_validator("telegram_customer_phone_numbers", "telegram_supplier_phone_numbers")
    @classmethod
    def customer_numbers(cls, value: str) -> str:
        numbers = [item.strip() for item in value.split(",") if item.strip()]
        if len(numbers) > 5000 or any(not re.fullmatch(r"\+[1-9][0-9]{7,14}", p) for p in numbers):
            raise ValueError("Use up to 5,000 comma-separated phone numbers in E.164 format.")
        return ",".join(dict.fromkeys(numbers))

    @field_validator("telegram_supplier_reminder_time")
    @classmethod
    def reminder_local_time(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError("Use a local reminder time in HH:MM format.")
        return value

    @field_validator("telegram_supplier_reminder_timezone")
    @classmethod
    def reminder_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Use an IANA timezone, for example Asia/Kolkata.") from None
        return value

    @field_validator("telegram_supplier_reminder_message")
    @classmethod
    def reminder_template(cls, value: str) -> str:
        try:
            for _, field, spec, conversion in Formatter().parse(value):
                if field is not None and (field != "month" or spec or conversion):
                    raise ValueError
            if not value.strip() or len(value.encode("utf-16-le")) // 2 > 3500:
                raise ValueError
        except (ValueError, UnicodeError):
            raise ValueError(
                "Reminder text must be short and use only the optional {month} placeholder."
            ) from None
        return value

    @property
    def telegram_allowed_phones(self) -> set[str]:
        return set(filter(None, self.telegram_customer_phone_numbers.split(",")))

    @property
    def telegram_allowed_supplier_phones(self) -> set[str]:
        return set(filter(None, self.telegram_supplier_phone_numbers.split(",")))

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token.strip() and self.telegram_chat_id)
