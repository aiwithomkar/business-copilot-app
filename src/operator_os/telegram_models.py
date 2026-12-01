from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from .models import StrictModel


class CampaignInput(StrictModel):
    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=3000)
    discount_percent: Decimal | None = Field(default=None, gt=0, le=100, decimal_places=2)

    def rendered(self) -> dict:
        discount = (
            f"\n\nDiscount: {self.discount_percent.normalize():f}%" if self.discount_percent else ""
        )
        text = f"{self.title}\n\n{self.message}{discount}\n\n/stop — Unsubscribe / बंद करें / ನಿಲ್ಲಿಸಿ"
        # Reserve space for the full owner preview and explicit launch command.
        if len(text.encode("utf-16-le")) // 2 > 3500:
            raise ValueError("Campaign message is too long for Telegram. Shorten it and try again.")
        return {"title": self.title, "text": text}


class ReminderInput(StrictModel):
    text: str = Field(min_length=1, max_length=1800)
    due_at: AwareDatetime

    @model_validator(mode="after")
    def future_time(self):
        current = datetime.now(UTC)
        if not current < self.due_at <= current + timedelta(days=366):
            raise ValueError(
                "Reminder time must be in the future, within one year, with a timezone."
            )
        if len(self.text.encode("utf-16-le")) // 2 > 3600:
            raise ValueError("Reminder text is too long.")
        return self


class ConfirmTelegramAction(StrictModel):
    confirmed: Literal[True]
