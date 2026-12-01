from datetime import UTC, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Path

from .errors import ConfigurationError
from .supplier_reminders import next_reminder_due, render_message
from .telegram_models import CampaignInput, ConfirmTelegramAction, ReminderInput
from .voice_campaign import REQUEST_KEY, VoiceCampaignInput, VoiceCampaigns


def telegram_router(settings, outbox, campaigns, service) -> APIRouter:
    router = APIRouter(prefix="/telegram", tags=["Telegram"])

    def masked(item):
        return {**item, "phone": "••••" + item["phone"][-4:]}

    def require_delivery():
        if not settings.telegram_enabled or not settings.telegram_configured:
            raise ConfigurationError(
                "Configure and enable Telegram in .env before sending messages."
            )

    @router.post("/voice-campaigns")
    async def voice_campaign(
        body: VoiceCampaignInput,
        idempotency_key: Annotated[str, Header(pattern=REQUEST_KEY)],
    ):
        require_delivery()
        return await VoiceCampaigns(settings, campaigns, service).submit(idempotency_key, body)

    @router.get("/voice-campaigns/{request_key}")
    def recover_voice_campaign(request_key: Annotated[str, Path(pattern=REQUEST_KEY)]):
        result = VoiceCampaigns(settings, campaigns, service).recover(request_key)
        if result is None:
            raise HTTPException(404, "No saved campaign request was found for this key.")
        return result

    @router.get("/status")
    def status():
        customers = campaigns.customers()
        return {
            "enabled": settings.telegram_enabled,
            "configured": settings.telegram_configured,
            "worker": service.state,
            "last_error": service.last_error,
            "bot_username": service.bot_username,
            "eligible_phone_count": len(settings.telegram_allowed_phones),
            "subscribed_customer_count": sum(
                c["active"] and c["phone"] in settings.telegram_allowed_phones for c in customers
            ),
            "supplier_reminders_enabled": settings.telegram_supplier_reminders_enabled,
            "eligible_supplier_phone_count": len(settings.telegram_allowed_supplier_phones),
            "subscribed_supplier_count": sum(
                s["active"] and s["phone"] in settings.telegram_allowed_supplier_phones
                for s in service.suppliers.subscribers()
            ),
            "note": "Customers must start the bot and share their own contact to subscribe.",
        }

    @router.get("/customers")
    def customers():
        return [
            {
                **c,
                "phone": "••••" + c["phone"][-4:],
                "eligible": c["phone"] in settings.telegram_allowed_phones,
            }
            for c in campaigns.customers()
        ]

    @router.post("/customers/{chat_id}/unsubscribe")
    def unsubscribe(chat_id: str, confirmation: ConfirmTelegramAction):
        customer = campaigns.unsubscribe(chat_id)
        if customer is None:
            raise HTTPException(404, "Subscriber not found.")
        return {**customer, "phone": "••••" + customer["phone"][-4:]}

    @router.get("/suppliers")
    def supplier_subscribers():
        return [
            {**masked(s), "eligible": s["phone"] in settings.telegram_allowed_supplier_phones}
            for s in service.suppliers.subscribers()
        ]

    @router.post("/suppliers/{chat_id}/unsubscribe")
    def unsubscribe_supplier(chat_id: str, confirmation: ConfirmTelegramAction):
        subscriber = service.suppliers.unsubscribe(chat_id)
        if subscriber is None:
            raise HTTPException(404, "Supplier subscriber not found.")
        return masked(subscriber)

    @router.get("/supplier-reminders")
    def supplier_reminders():
        return {
            "enabled": settings.telegram_supplier_reminders_enabled,
            "telegram_enabled": settings.telegram_enabled,
            "worker": service.state,
            "timezone": settings.telegram_supplier_reminder_timezone,
            "time_of_day": settings.telegram_supplier_reminder_time,
            "message_template": settings.telegram_supplier_reminder_message,
            "eligible_phone_count": len(settings.telegram_allowed_supplier_phones),
            "schedules": [masked(s) for s in service.suppliers.schedules()],
            "occurrences": [masked(o) for o in service.suppliers.occurrences()],
        }

    @router.post("/supplier-reminders/preview")
    def preview_supplier_reminder():
        timezone = settings.telegram_supplier_reminder_timezone
        period, due_at = next_reminder_due(
            datetime.now(UTC), timezone, settings.telegram_supplier_reminder_time
        )
        return {
            "period": period,
            "due_at": due_at,
            "due_at_local": datetime.fromisoformat(due_at)
            .astimezone(ZoneInfo(timezone))
            .isoformat(),
            "timezone": timezone,
            "text": render_message(settings, period),
            "eligible_phone_count": len(settings.telegram_allowed_supplier_phones),
            "sent": False,
            "note": "Preview only. Existing schedules may have a different next due time. "
            "Delivery requires Telegram enabled, supplier reminders enabled, and supplier opt-in.",
        }

    @router.post("/campaigns", status_code=201)
    def create_campaign(
        body: CampaignInput,
        idempotency_key: Annotated[str, Header(min_length=8, max_length=128)],
    ):
        try:
            return campaigns.create_campaign(body.rendered(), event_key=f"api:{idempotency_key}")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/campaigns")
    def list_campaigns():
        return campaigns.campaigns()

    @router.get("/campaigns/{campaign_id}")
    def campaign(campaign_id: str):
        result = campaigns.campaign(campaign_id)
        if result is None:
            raise HTTPException(404, "Campaign not found.")
        return result

    @router.post("/campaigns/{campaign_id}/launch")
    def launch(campaign_id: str, confirmation: ConfirmTelegramAction):
        require_delivery()
        try:
            return service.launch_campaign(campaign_id)
        except KeyError:
            raise HTTPException(404, "Campaign not found.") from None

    @router.get("/notifications")
    def notifications():
        return outbox.notifications()

    @router.post("/test")
    def test_notification(
        confirmation: ConfirmTelegramAction,
        idempotency_key: Annotated[str, Header(min_length=8, max_length=128)],
    ):
        require_delivery()
        return outbox.enqueue(
            f"owner-test:{idempotency_key}",
            settings.telegram_chat_id,
            "Operator OS: Telegram is connected. Campaign and reminder notifications will arrive here.",
        )

    @router.post("/reminders", status_code=201)
    def reminder(
        body: ReminderInput,
        idempotency_key: Annotated[str, Header(min_length=8, max_length=128)],
    ):
        require_delivery()
        return outbox.enqueue(
            f"reminder-api:{idempotency_key}",
            settings.telegram_chat_id,
            "Reminder / याद दिलाना / ಜ್ಞಾಪನೆ\n" + body.text,
            kind="reminder",
            due_at=body.due_at.astimezone(UTC).isoformat(),
        )

    @router.get("/reminders")
    def reminders():
        return outbox.reminders()

    @router.post("/reminders/{reminder_id}/cancel")
    def cancel_reminder(reminder_id: str, confirmation: ConfirmTelegramAction):
        try:
            return outbox.cancel_reminder(reminder_id)
        except KeyError:
            raise HTTPException(404, "Reminder not found.") from None

    return router
