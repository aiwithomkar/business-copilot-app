from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Language = Literal["en", "hi", "kn"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Phone = Annotated[str, StringConstraints(pattern=r"^\+[1-9][0-9]{7,14}$")]
Transcript = Annotated[str, StringConstraints(strip_whitespace=False, max_length=6000)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class SupplierInput(StrictModel):
    name: Name
    phone: Phone
    language: Language = "hi"
    aliases: list[Name] = Field(default_factory=list, max_length=10)


class OrderItem(StrictModel):
    name: Name
    quantity: Decimal = Field(gt=0, le=100_000, max_digits=12, decimal_places=3)
    unit: Annotated[str, StringConstraints(min_length=1, max_length=40)]


class OrderInput(StrictModel):
    supplier_id: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    shop_name: Name
    owner_name: Name
    language: Language = "hi"
    items: list[OrderItem] = Field(min_length=1, max_length=30)
    delivery_address: Annotated[str, StringConstraints(min_length=3, max_length=1000)]
    delivery_window: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    special_instructions: str = Field(default="", max_length=1000)
    original_transcript: Transcript = ""
    order_mode: Literal["quote_only", "place_order"] = "quote_only"
    max_total_inr: Decimal | None = Field(default=None, gt=0, le=1_000_000, decimal_places=2)

    @model_validator(mode="after")
    def requires_budget(self):
        if self.order_mode == "place_order" and self.max_total_inr is None:
            raise ValueError("A maximum total in INR is required to authorize an order.")
        return self


class CallBriefInput(StrictModel):
    """A reviewed conversation brief grants no purchase or payment authority."""

    supplier_id: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    shop_name: Name
    owner_name: Name
    language: Language = "hi"
    original_transcript: Transcript

    @field_validator("original_transcript")
    @classmethod
    def nonblank_context(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Describe what the supplier conversation is about.")
        return value


class VoiceCallInput(StrictModel):
    shop_name: Name
    owner_name: Name
    language: Language = "hi"
    original_transcript: Transcript
    expected_mode: Literal["demo", "live"]

    @field_validator("original_transcript")
    @classmethod
    def nonblank_context(cls, value: str) -> str:
        return CallBriefInput.nonblank_context(value)


class ConfirmCall(StrictModel):
    confirmed: Literal[True]
    expected_mode: Literal["demo", "live"] | None = None

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_boolean_confirmation(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError("An explicit true confirmation is required.")
        return value


class TextCommand(StrictModel):
    text: Transcript = Field(min_length=1)
    language: Language = "hi"


class SpeechRequest(StrictModel):
    text: str = Field(min_length=1, max_length=2000)
    language: Language = "hi"


class ReconcileRequest(StrictModel):
    execution_id: UUID


TERMINAL_STATUSES = {
    "completed",
    "no-answer",
    "busy",
    "failed",
    "canceled",
    "stopped",
    "error",
    "balance-low",
}
STATUS_RANK = {
    "created": 0,
    "queued": 1,
    "scheduled": 1,
    "rescheduled": 1,
    "initiated": 2,
    "ringing": 3,
    "in-progress": 4,
    "call-disconnected": 5,
    **{status: 6 for status in TERMINAL_STATUSES},
}
