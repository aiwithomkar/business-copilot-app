"""Private owner commands, verified customer opt-in, and durable delivery."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from .database import DatabaseError, worker_lock
from .store import Conflict
from .supplier_reminders import SupplierReminderStore
from .telegram_client import TelegramClient, TelegramError
from .telegram_models import CampaignInput

OWNER_HELP = (
    "Operator OS campaigns\n"
    "/campaign Title | Message — create a draft and preview\n"
    "/launch CAMPAIGN_ID — send that draft to subscribed customers\n"
    "/campaigns — delivery results\n"
    "/remind MINUTES Message — remind me later\n"
    "/reminders — list reminders\n"
    "/cancel REMINDER_ID — cancel a reminder\n\n"
    "Suppliers: /supplier — subscribe to month-end payment reminders; /stop_payments — stop them.\n\n"
    "Write offers in Hindi, English, or Kannada. Customers must /start this bot "
    "and share their own phone contact to subscribe. Phone numbers alone cannot receive bot messages."
)

CUSTOMER_TEXT = {
    "en": {
        "invite": "Subscribe to this shop's sale and discount messages by sharing your own phone contact below. Only existing customers on the shop's list can join. Send /stop at any time to unsubscribe.",
        "button": "Share my phone and subscribe",
        "joined": "You are subscribed to this shop's offers. Send /stop to unsubscribe.",
        "stopped": "You are unsubscribed. Pending campaign messages have been cancelled. Send /subscribe to join again.",
        "own_contact": "Use the button to share your own Telegram phone contact, rather than typing a number or forwarding another person's contact.",
        "not_listed": "This phone is not on the shop's customer list. Ask the shop owner to add it, then use /subscribe again.",
    },
    "hi": {
        "invite": "दुकान की सेल और छूट के संदेश पाने के लिए नीचे अपना फ़ोन संपर्क साझा करें। केवल दुकान की ग्राहक सूची में शामिल नंबर जुड़ सकते हैं। संदेश बंद करने के लिए कभी भी /stop भेजें।",
        "button": "अपना नंबर साझा करके जुड़ें",
        "joined": "आप दुकान के ऑफ़र संदेशों के लिए जुड़ गए हैं। बंद करने के लिए /stop भेजें।",
        "stopped": "आपने ऑफ़र संदेश बंद कर दिए हैं। बाकी अभियान संदेश रद्द कर दिए गए हैं। फिर जुड़ने के लिए /subscribe भेजें।",
        "own_contact": "नीचे बटन से अपना Telegram फ़ोन संपर्क साझा करें। नंबर लिखकर या किसी दूसरे का संपर्क भेजकर सत्यापन नहीं होगा।",
        "not_listed": "यह नंबर दुकान की ग्राहक सूची में नहीं है। दुकानदार से इसे जोड़ने के लिए कहें, फिर /subscribe भेजें।",
    },
    "kn": {
        "invite": "ಅಂಗಡಿಯ ಮಾರಾಟ ಮತ್ತು ರಿಯಾಯಿತಿ ಸಂದೇಶಗಳನ್ನು ಪಡೆಯಲು ಕೆಳಗೆ ನಿಮ್ಮ ಸ್ವಂತ ಫೋನ್ ಸಂಪರ್ಕವನ್ನು ಹಂಚಿಕೊಳ್ಳಿ. ಅಂಗಡಿಯ ಗ್ರಾಹಕರ ಪಟ್ಟಿಯಲ್ಲಿರುವವರು ಮಾತ್ರ ಸೇರಬಹುದು. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು /stop ಕಳುಹಿಸಿ.",
        "button": "ನನ್ನ ಫೋನ್ ಹಂಚಿಕೊಂಡು ಸೇರಿ",
        "joined": "ನೀವು ಅಂಗಡಿಯ ಕೊಡುಗೆ ಸಂದೇಶಗಳಿಗೆ ಸೇರಿದ್ದೀರಿ. ನಿಲ್ಲಿಸಲು /stop ಕಳುಹಿಸಿ.",
        "stopped": "ನಿಮ್ಮ ಚಂದಾದಾರಿಕೆ ನಿಲ್ಲಿಸಲಾಗಿದೆ. ಬಾಕಿಯಿರುವ ಪ್ರಚಾರ ಸಂದೇಶಗಳನ್ನು ರದ್ದುಗೊಳಿಸಲಾಗಿದೆ. ಮತ್ತೆ ಸೇರಲು /subscribe ಕಳುಹಿಸಿ.",
        "own_contact": "ಬಟನ್ ಬಳಸಿ ನಿಮ್ಮ ಸ್ವಂತ Telegram ಫೋನ್ ಸಂಪರ್ಕವನ್ನು ಹಂಚಿಕೊಳ್ಳಿ. ಬೇರೆಯವರ ಸಂಪರ್ಕ ಅಥವಾ ಟೈಪ್ ಮಾಡಿದ ಸಂಖ್ಯೆಯನ್ನು ಬಳಸಬೇಡಿ.",
        "not_listed": "ಈ ಸಂಖ್ಯೆ ಅಂಗಡಿಯ ಗ್ರಾಹಕರ ಪಟ್ಟಿಯಲ್ಲಿಲ್ಲ. ಅದನ್ನು ಸೇರಿಸಲು ಅಂಗಡಿಯ ಮಾಲೀಕರನ್ನು ಕೇಳಿ, ನಂತರ /subscribe ಕಳುಹಿಸಿ.",
    },
}

SUPPLIER_TEXT = {
    "en": {
        "invite": "Receive this shop's month-end reminders to settle any outstanding balance. Share your own phone contact below to subscribe. Only suppliers on the shop's list can join. Send /stop_payments to stop payment reminders, or /stop to stop campaigns too.",
        "button": "Subscribe to payment reminders",
        "joined": "You are subscribed to month-end payment reminders. Send /stop_payments to unsubscribe.",
        "stopped": "Payment reminders stopped. Pending payment reminders have been cancelled. Use /supplier to join again.",
        "all_stopped": "Campaigns and payment reminders stopped; pending messages cancelled. Use /subscribe for offers or /supplier for payment reminders to join again.",
        "not_listed": "This phone is not on the shop's supplier list. Ask the shop owner to add it, then use /supplier again.",
        "choose": "Use /supplier for month-end payment reminders or /subscribe for offers, then share your own contact using the button.",
    },
    "hi": {
        "invite": "महीने के अंत में दुकान की बकाया राशि चुकाने के रिमाइंडर पाने के लिए नीचे अपना फ़ोन संपर्क साझा करें। केवल सप्लायर सूची के नंबर जुड़ सकते हैं। रिमाइंडर बंद करने के लिए /stop_payments, और ऑफ़र भी बंद करने के लिए /stop भेजें।",
        "button": "भुगतान रिमाइंडर के लिए जुड़ें",
        "joined": "आप महीने के अंत के भुगतान रिमाइंडर के लिए जुड़ गए हैं। बंद करने के लिए /stop_payments भेजें।",
        "stopped": "भुगतान रिमाइंडर बंद कर दिए गए हैं। बाकी भुगतान रिमाइंडर रद्द कर दिए गए हैं। फिर जुड़ने के लिए /supplier भेजें।",
        "all_stopped": "ऑफ़र और भुगतान रिमाइंडर बंद कर दिए गए हैं। बाकी संदेश रद्द कर दिए गए हैं। ऑफ़र के लिए /subscribe या भुगतान रिमाइंडर के लिए /supplier भेजें।",
        "not_listed": "यह नंबर दुकान की सप्लायर सूची में नहीं है। दुकानदार से इसे जोड़ने के लिए कहें, फिर /supplier भेजें।",
        "choose": "भुगतान रिमाइंडर के लिए /supplier या ऑफ़र के लिए /subscribe भेजें, फिर बटन से अपना संपर्क साझा करें।",
    },
    "kn": {
        "invite": "ತಿಂಗಳ ಕೊನೆಯಲ್ಲಿ ಅಂಗಡಿಗೆ ಬಾಕಿ ಮೊತ್ತ ಪಾವತಿಸುವ ಜ್ಞಾಪನೆಗಳಿಗಾಗಿ ಕೆಳಗೆ ನಿಮ್ಮ ಸ್ವಂತ ಫೋನ್ ಸಂಪರ್ಕ ಹಂಚಿಕೊಳ್ಳಿ. ಪೂರೈಕೆದಾರರ ಪಟ್ಟಿಯಲ್ಲಿರುವವರು ಮಾತ್ರ ಸೇರಬಹುದು. ಪಾವತಿ ಜ್ಞಾಪನೆ ನಿಲ್ಲಿಸಲು /stop_payments, ಕೊಡುಗೆಗಳನ್ನೂ ನಿಲ್ಲಿಸಲು /stop ಕಳುಹಿಸಿ.",
        "button": "ಪಾವತಿ ಜ್ಞಾಪನೆಗಳಿಗೆ ಸೇರಿ",
        "joined": "ನೀವು ತಿಂಗಳ ಕೊನೆಯ ಪಾವತಿ ಜ್ಞಾಪನೆಗಳಿಗೆ ಸೇರಿದ್ದೀರಿ. ನಿಲ್ಲಿಸಲು /stop_payments ಕಳುಹಿಸಿ.",
        "stopped": "ಪಾವತಿ ಜ್ಞಾಪನೆಗಳನ್ನು ನಿಲ್ಲಿಸಲಾಗಿದೆ. ಬಾಕಿ ಇರುವ ಜ್ಞಾಪನೆಗಳನ್ನು ರದ್ದುಗೊಳಿಸಲಾಗಿದೆ. ಮತ್ತೆ ಸೇರಲು /supplier ಕಳುಹಿಸಿ.",
        "all_stopped": "ಕೊಡುಗೆಗಳು ಮತ್ತು ಪಾವತಿ ಜ್ಞಾಪನೆಗಳನ್ನು ನಿಲ್ಲಿಸಲಾಗಿದೆ. ಬಾಕಿ ಸಂದೇಶಗಳನ್ನು ರದ್ದುಗೊಳಿಸಲಾಗಿದೆ. ಕೊಡುಗೆಗಳಿಗೆ /subscribe ಅಥವಾ ಪಾವತಿ ಜ್ಞಾಪನೆಗಳಿಗೆ /supplier ಕಳುಹಿಸಿ.",
        "not_listed": "ಈ ಸಂಖ್ಯೆ ಅಂಗಡಿಯ ಪೂರೈಕೆದಾರರ ಪಟ್ಟಿಯಲ್ಲಿಲ್ಲ. ಅದನ್ನು ಸೇರಿಸಲು ಅಂಗಡಿಯ ಮಾಲೀಕರನ್ನು ಕೇಳಿ, ನಂತರ /supplier ಕಳುಹಿಸಿ.",
        "choose": "ಪಾವತಿ ಜ್ಞಾಪನೆಗಳಿಗೆ /supplier ಅಥವಾ ಕೊಡುಗೆಗಳಿಗೆ /subscribe ಕಳುಹಿಸಿ, ನಂತರ ಬಟನ್ ಬಳಸಿ ನಿಮ್ಮ ಸಂಪರ್ಕ ಹಂಚಿಕೊಳ್ಳಿ.",
    },
}


class TelegramService:
    def __init__(self, settings, http, outbox, campaigns, suppliers=None):
        self.settings = settings
        self.http = http
        self.outbox = outbox
        self.campaigns = campaigns
        self.suppliers = suppliers if suppliers is not None else SupplierReminderStore(outbox.path)
        self.bot_id = ""
        self.bot_username = None
        self.state = "disabled"
        self.last_error = None
        self._worker_guard = None

    def client(self, chat_id=None):
        return TelegramClient(
            self.http,
            self.settings.telegram_bot_token,
            chat_id or self.settings.telegram_chat_id,
        )

    def launch_campaign(self, campaign_id: str) -> dict:
        campaign = self.campaigns.launch_campaign(
            campaign_id, self.settings.telegram_allowed_phones, self.outbox
        )
        self.outbox.enqueue(
            f"campaign-launched:{campaign_id}",
            self.settings.telegram_chat_id,
            f"Campaign queued: {campaign['title']}\n"
            f"Subscribed recipients: {campaign['recipient_count']}\n"
            f"Campaign ID: {campaign_id}\nUse /campaigns to check delivery.",
            kind="campaign_report",
            related_id=campaign_id,
        )
        return campaign

    def _reply(self, key: str, chat_id: str, text: str, reply_markup=None):
        return self.outbox.enqueue(
            key,
            chat_id,
            text,
            kind="bot_reply",
            related_id=self.bot_id,
            reply_markup=reply_markup,
        )

    async def process_update(self, update: dict):
        await asyncio.to_thread(self._process_update, update)

    def _process_update(self, update: dict):
        update_id = update.get("update_id")
        message = update.get("message")
        if type(update_id) is not int or update_id < 0 or not isinstance(message, dict):
            return
        sender, chat = message.get("from"), message.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return
        if (
            chat.get("type") != "private"
            or sender.get("is_bot") is not False
            or type(sender.get("id")) is not int
            or sender["id"] <= 0
            or type(chat.get("id")) is not int
            or chat["id"] != sender["id"]
            or sender["id"] >= 2**52
        ):
            return
        chat_id = str(chat["id"])
        key = f"telegram:{self.bot_id}:update:{update_id}:reply"
        if self.outbox.notification_by_key(key):
            return
        text = message.get("text", "")
        if not isinstance(text, str) or len(text) > 6000:
            return
        command, _, arguments = text.strip().partition(" ")
        command, _, addressed_bot = command.partition("@")
        if addressed_bot and addressed_bot.casefold() != (self.bot_username or "").casefold():
            return
        command, arguments = command.lower(), arguments.strip()
        strings = CUSTOMER_TEXT[self.settings.telegram_language]
        supplier_strings = SUPPLIER_TEXT[self.settings.telegram_language]
        if command in {"/stop", "/stop_payments"}:
            self.suppliers.unsubscribe(chat_id)
            if command == "/stop":
                self.campaigns.unsubscribe(chat_id)
            self._reply(
                key,
                chat_id,
                supplier_strings["all_stopped" if command == "/stop" else "stopped"],
                {"remove_keyboard": True},
            )
            return
        supplier_signup = command == "/supplier" or (
            command == "/start" and arguments.lower() == "supplier"
        )
        if supplier_signup:
            self.campaigns.cancel_subscription_request(chat_id)
            self.suppliers.request_subscription(chat_id, self.bot_id)
            self._contact_invite(key, chat_id, supplier_strings)
            return
        if command == "/subscribe":
            # Owners can explicitly opt into offers for their own allowed phone,
            # just like customers. Owner /start remains the management help flow.
            self.suppliers.cancel_subscription_request(chat_id)
            self.campaigns.request_subscription(chat_id, self.bot_id)
            self._contact_invite(key, chat_id, strings)
            return
        supplier_invite = self.suppliers.has_subscription_request(chat_id, self.bot_id)
        marketing_invite = self.campaigns.has_subscription_request(chat_id, self.bot_id)
        subscriber = self.suppliers.subscriber_by_chat(chat_id)
        supplier_replay = bool(
            subscriber
            and subscriber["active"]
            and subscriber["bot_id"] == self.bot_id
            and subscriber["last_subscription_key"] == key
        )
        if chat_id == self.settings.telegram_chat_id and not (
            message.get("contact") is not None
            and (supplier_invite or supplier_replay or marketing_invite)
        ):
            self._owner_command(key, chat_id, command, arguments, message)
            return
        contact = message.get("contact")
        if contact is not None:
            # Only Telegram's contact for this sender can establish ownership.
            if (
                not isinstance(contact, dict)
                or type(contact.get("user_id")) is not int
                or contact["user_id"] != sender["id"]
                or message.get("forward_origin")
            ):
                self._reply(key, chat_id, strings["own_contact"])
                return
            phone = contact.get("phone_number")
            if not isinstance(phone, str):
                return
            phone = re.sub(r"[\s()\-]", "", phone)
            phone = phone if phone.startswith("+") else "+" + phone
            if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
                self._reply(key, chat_id, strings["own_contact"])
                return
            if supplier_invite and marketing_invite:
                self._reply(key, chat_id, supplier_strings["choose"], {"remove_keyboard": True})
                return
            if supplier_invite or supplier_replay:
                if phone not in self.settings.telegram_allowed_supplier_phones:
                    self._reply(
                        key, chat_id, supplier_strings["not_listed"], {"remove_keyboard": True}
                    )
                    return
                try:
                    self.suppliers.subscribe(phone, chat_id, bot_id=self.bot_id, request_key=key)
                except Conflict as exc:
                    self._reply(key, chat_id, str(exc))
                    return
                self._reply(key, chat_id, supplier_strings["joined"], {"remove_keyboard": True})
                return
            if not marketing_invite:
                self._reply(key, chat_id, supplier_strings["choose"], {"remove_keyboard": True})
                return
            if phone not in self.settings.telegram_allowed_phones:
                self._reply(key, chat_id, strings["not_listed"], {"remove_keyboard": True})
                return
            try:
                self.campaigns.subscribe(phone, chat_id, bot_id=self.bot_id)
            except Conflict as exc:
                self._reply(key, chat_id, str(exc))
                return
            self._reply(key, chat_id, strings["joined"], {"remove_keyboard": True})
            return
        if command == "/help":
            self._reply(key, chat_id, supplier_strings["choose"])
            return
        if command == "/start":
            self.suppliers.cancel_subscription_request(chat_id)
            self.campaigns.request_subscription(chat_id, self.bot_id)
            self._contact_invite(key, chat_id, strings)

    def _contact_invite(self, key, chat_id, strings):
        self._reply(
            key,
            chat_id,
            strings["invite"],
            {
                "keyboard": [[{"text": strings["button"], "request_contact": True}]],
                "resize_keyboard": True,
                "one_time_keyboard": True,
            },
        )

    def _owner_command(self, key, chat_id, command, arguments, message):
        try:
            if command == "/campaign":
                title, separator, content = arguments.partition("|")
                if not separator:
                    raise ValueError("Use /campaign Title | Message, then review the draft.")
                body = CampaignInput(title=title.strip(), message=content.strip()).rendered()
                campaign = self.campaigns.create_campaign(body, event_key=key + ":draft")
                audience = sum(
                    c["active"] and c["phone"] in self.settings.telegram_allowed_phones
                    for c in self.campaigns.customers()
                )
                preview = campaign["text"]
                self._reply(
                    key,
                    chat_id,
                    f"DRAFT — no customers messaged\n{preview}\n\n"
                    f"Eligible subscribers now: {audience}\n"
                    f"To send: /launch {campaign['id']}",
                )
            elif command == "/launch":
                campaign = self.launch_campaign(arguments)
                self._reply(
                    key,
                    chat_id,
                    f"Campaign {campaign['id']} queued for {campaign['recipient_count']} subscribers. "
                    "Repeating /launch for this ID will not send it again.",
                )
            elif command == "/campaigns":
                lines = []
                for item in self.campaigns.campaigns(limit=5):
                    counts = item["delivery_counts"]
                    lines.append(
                        f"{item['title']}\n{item['id']}\n"
                        f"Sent: {counts['sent']} | Pending: {counts['pending'] + counts['sending']} | "
                        f"Failed: {counts['failed']} | Unknown: {counts['delivery_unknown']} | "
                        f"Cancelled: {counts['cancelled']}"
                    )
                self._reply(
                    key,
                    chat_id,
                    "\n\n".join(lines) or "No campaigns yet. Use /campaign Title | Message.",
                )
            elif command == "/remind":
                minutes, _, reminder_text = arguments.partition(" ")
                if (
                    not minutes.isdecimal()
                    or not 1 <= int(minutes) <= 525600
                    or not reminder_text.strip()
                ):
                    raise ValueError("Use /remind MINUTES Message (1–525600 minutes).")
                if len(reminder_text.encode("utf-16-le")) // 2 > 3600:
                    raise ValueError("Shorten the reminder message.")
                reminder_key = key + ":reminder"
                reminder = self.outbox.notification_by_key(reminder_key)
                if reminder is None:
                    reminder = self.outbox.enqueue(
                        reminder_key,
                        chat_id,
                        "Reminder\n" + reminder_text.strip(),
                        kind="reminder",
                        due_at=(datetime.now(UTC) + timedelta(minutes=int(minutes))).isoformat(),
                    )
                self._reply(
                    key, chat_id, f"Reminder saved: {reminder['id']}\nDue: {reminder['due_at']}"
                )
            elif command == "/reminders":
                rows = self.outbox.reminders(limit=10)
                self._reply(
                    key,
                    chat_id,
                    "\n\n".join(
                        f"{r['id']} | {r['status']}\n{r['due_at']}\n{r['text'][:100]}" for r in rows
                    )
                    or "No reminders saved.",
                )
            elif command == "/cancel":
                reminder = self.outbox.notification(arguments)
                if not reminder or reminder["chat_id"] != chat_id or reminder["kind"] != "reminder":
                    raise ValueError("Reminder not found.")
                self.outbox.cancel_reminder(arguments)
                self._reply(key, chat_id, "Reminder cancelled.")
            else:
                self._reply(key, chat_id, OWNER_HELP)
        except ValidationError:
            self._reply(
                key,
                chat_id,
                "Invalid campaign. Use /campaign Title | Message (title up to 120 characters; message up to 3000).",
            )
        except (ValueError, Conflict) as exc:
            self._reply(key, chat_id, str(exc))
        except KeyError:
            self._reply(key, chat_id, "Campaign or reminder not found. Check the ID and try again.")

    def _finish(self, job: dict, **result):
        try:
            return self.outbox.finish(job["id"], job["claim_token"], **result)
        except Conflict:
            # A lease may expire while the machine sleeps or a send is in flight.
            # Preserve delivery_unknown and continue other jobs; never resend this one.
            return self.outbox.notification(job["id"])

    def _prepare_delivery(self):
        if self._worker_guard is not None:
            self._worker_guard.check()
        job = self.outbox.claim_due()
        if job is None:
            return None
        if job["kind"] == "campaign":
            customer = self.campaigns.customer_by_chat(job["chat_id"])
            if (
                not customer
                or not customer["active"]
                or customer["phone"] not in self.settings.telegram_allowed_phones
            ):
                self._finish(
                    job,
                    status="cancelled",
                    error="Customer is no longer subscribed or eligible.",
                )
                return False
        elif job["kind"] == "supplier_payment_reminder":
            if not self.suppliers.can_send(job, self.settings):
                self._finish(
                    job,
                    status="cancelled",
                    error="Supplier reminder is no longer eligible, subscribed, or current.",
                )
                return False
        elif job["kind"] == "bot_reply":
            if job["related_id"] != self.bot_id:
                self._finish(
                    job,
                    status="cancelled",
                    error="Reply belongs to a different bot.",
                )
                return False
        elif job["chat_id"] != self.settings.telegram_chat_id:
            self._finish(
                job,
                status="cancelled",
                error="Owner destination changed.",
            )
            return False
        return job

    async def deliver_one(self) -> bool:
        job = await asyncio.to_thread(self._prepare_delivery)
        if job is None:
            return False
        if job is False:
            return True
        try:
            client = self.client(job["chat_id"])
            if job.get("document"):
                message_id = await client.send_document(
                    job["document"].encode("utf-8"), job["filename"], job["text"]
                )
            else:
                message_id = await client.send_message(job["text"], job.get("reply_markup"))
        except TelegramError as exc:
            status = "delivery_unknown" if exc.ambiguous else "failed"
            retry_after = None
            if not exc.ambiguous and exc.retry_after is not None:
                status, retry_after = "pending", max(exc.retry_after, 1)
            await asyncio.to_thread(
                self._finish,
                job,
                status=status,
                error=str(exc),
                retry_after=retry_after,
            )
            self.last_error = str(exc)
        except asyncio.CancelledError:
            await asyncio.to_thread(
                self._finish,
                job,
                status="delivery_unknown",
                error="Worker stopped during delivery; check Telegram before sending again.",
            )
            raise
        else:
            await asyncio.to_thread(self._finish, job, status="sent", message_id=message_id)
        return True

    def queue_campaign_reports(self):
        # Scan every launched campaign, not only the most recent UI page.
        with self.campaigns.connect() as db:
            ids = [row["id"] for row in db.execute("SELECT id FROM marketing_campaigns")]
        for campaign_id in ids:
            key = f"campaign-finished:{campaign_id}"
            if self.outbox.notification_by_key(key):
                continue
            campaign = self.campaigns.campaign(campaign_id)
            counts = campaign["delivery_counts"]
            if not campaign["launched_at"] or counts["pending"] or counts["sending"]:
                continue
            self.outbox.enqueue(
                key,
                self.settings.telegram_chat_id,
                f"Campaign delivery report: {campaign['title']}\n"
                f"Sent: {counts['sent']}\nFailed: {counts['failed']}\n"
                f"Delivery uncertain: {counts['delivery_unknown']}\nCancelled: {counts['cancelled']}\n"
                f"Campaign ID: {campaign_id}\nSent means Telegram accepted the message, not that it was read.",
                kind="campaign_report",
                related_id=campaign_id,
            )

    async def _poll(self, *, drain: bool = False):
        while True:
            offset = await asyncio.to_thread(self.outbox.get_offset, self.bot_id)
            try:
                updates = await self.client().get_updates(offset, timeout=0 if drain else 25)
            except TelegramError as exc:
                self.last_error = str(exc)
                if exc.status_code in {401, 403, 409}:
                    raise
                await asyncio.sleep(max(exc.retry_after or 5, 1))
                continue
            for update in sorted(updates, key=lambda u: u["update_id"]):
                if offset is not None and update["update_id"] < offset:
                    continue
                await self.process_update(update)
                offset = update["update_id"] + 1
                await asyncio.to_thread(self.outbox.save_offset, self.bot_id, offset)
            if not updates:
                if drain:
                    return
                await asyncio.sleep(0.5)

    async def _deliver(self):
        while True:
            await asyncio.to_thread(self.suppliers.sync_and_schedule, self.settings)
            sent = await self.deliver_one()
            await asyncio.to_thread(self.queue_campaign_reports)
            # Stay below Telegram's private-chat per-second limit, also for replies.
            await asyncio.sleep(1.1 if sent else 2)

    async def run(self):
        try:
            await self._run()
        except DatabaseError as exc:
            self.state, self.last_error = "error", str(exc)

    async def _run(self):
        if not self.settings.telegram_enabled:
            return
        if not self.settings.telegram_configured:
            self.state, self.last_error = (
                "not_configured",
                "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.",
            )
            return
        local_lock = Path(self.settings.operator_db_path).resolve().with_suffix(".telegram.lock")
        with worker_lock(self.outbox.path, local_lock) as guard:
            if guard is None:
                self.state, self.last_error = (
                    "already_running",
                    "A Telegram worker already owns this database.",
                )
                return
            self._worker_guard = guard
            tasks = []
            try:
                self.state = "starting"
                me = await self.client().get_me()
                self.bot_id = str(me["id"])
                self.bot_username = me.get("username")
                info = await self.client().get_webhook_info()
                if info.get("url"):
                    self.state, self.last_error = (
                        "blocked",
                        "This bot has an existing webhook. Use a dedicated bot or remove that webhook before enabling polling.",
                    )
                    return
                # Process offline opt-outs before scheduling or sending catch-up jobs.
                # Poll to an empty response with committed offsets; no outbound task
                # runs while the backlog is unavailable or still being processed.
                self.state = "syncing_updates"
                await self._poll(drain=True)
                self.state = "running"
                tasks = [asyncio.create_task(self._poll()), asyncio.create_task(self._deliver())]
                await asyncio.gather(*tasks)
            except TelegramError as exc:
                self.state, self.last_error = "error", str(exc)
            except asyncio.CancelledError:
                self.state = "stopped"
                raise
            except Exception:
                # Never log arbitrary provider exceptions: Telegram URLs include the token.
                self.state, self.last_error = (
                    "error",
                    "Telegram worker stopped. Check local configuration and restart.",
                )
            finally:
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                self._worker_guard = None
