"""Device-facing API. Audio interpretation cannot directly place a call."""

import asyncio
import hmac
import json
from contextlib import asynccontextmanager, suppress
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Path, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from .bolna import BolnaClient
from .call_assessment import CallAssessor, empty_outcome, input_hash, present_call
from .campaign_store import CampaignStore
from .config import Settings
from .dashboard_assistant import MAX_DASHBOARD_REQUEST_BYTES, DashboardAssistant
from .dashboard_models import DashboardAnswer, DashboardAsk
from .database import DatabaseError, close_pools, is_postgres
from .errors import ConfigurationError, ProviderError
from .intents import IntentParser
from .models import (
    CallBriefInput,
    ConfirmCall,
    Language,
    OrderInput,
    ReconcileRequest,
    SpeechRequest,
    SupplierInput,
    TextCommand,
    VoiceCallInput,
)
from .notification_store import NotificationStore
from .openai_speech import OpenAISpeech
from .store import Conflict, Store
from .telegram_routes import telegram_router
from .telegram_service import TelegramService

auth_scheme = HTTPBearer(auto_error=False)


def order_readback(order: dict) -> str:
    items = "; ".join(f"{i['name']}: {i['quantity']} {i['unit']}" for i in order["items"])
    supplier = order["supplier"]["name"]
    limit = order["max_total_inr"] or "—"
    language = order["language"]
    if order.get("conversation_style") == "brief_order":
        text = order["original_transcript"]
        if language == "hi":
            return f"{supplier} को यही अनुरोध बताएँ: {text}। उपलब्धता पूछें और जवाब लेकर कॉल समाप्त करें।"
        if language == "kn":
            return f"{supplier} ಅವರಿಗೆ ಇದೇ ವಿನಂತಿ ತಿಳಿಸಿ: {text}. ಲಭ್ಯತೆ ಕೇಳಿ, ಉತ್ತರ ಪಡೆದು ಕರೆ ಮುಗಿಸಿ."
        return f"Tell {supplier} this exact request: {text}. Ask availability, acknowledge the answer, and end the call."
    if order.get("call_purpose") == "conversation":
        text = order["original_transcript"]
        if language == "hi":
            return f"{supplier} से इस अनुरोध पर बात करें: {text}। बिना मंजूर बजट के खरीद या भुगतान की अनुमति नहीं है।"
        if language == "kn":
            return f"{supplier} ಅವರೊಂದಿಗೆ ಈ ವಿನಂತಿಯ ಬಗ್ಗೆ ಮಾತನಾಡಿ: {text}. ಅನುಮೋದಿತ ಬಜೆಟ್ ಇಲ್ಲದೆ ಖರೀದಿ ಅಥವಾ ಪಾವತಿಗೆ ಅನುಮತಿ ಇಲ್ಲ."
        return f"Discuss this request with {supplier}: {text}. No purchase or payment is authorized without an approved budget."
    if language == "hi":
        mode = (
            "केवल कीमत और उपलब्धता पूछनी है"
            if order["order_mode"] == "quote_only"
            else f"कुल सीमा {limit} रुपये है"
        )
        return f"{supplier} को कॉल: {items}। डिलीवरी: {order['delivery_window']}। पता: {order['delivery_address']}। {mode}। कॉल शुरू करने से पहले पुष्टि करें।"
    if language == "kn":
        mode = (
            "ಬೆಲೆ ಮತ್ತು ಲಭ್ಯತೆಯನ್ನು ಮಾತ್ರ ಕೇಳಬೇಕು"
            if order["order_mode"] == "quote_only"
            else f"ಒಟ್ಟು ಮಿತಿ {limit} ರೂಪಾಯಿಗಳು"
        )
        return f"{supplier} ಅವರಿಗೆ ಕರೆ: {items}. ವಿತರಣೆ: {order['delivery_window']}. ವಿಳಾಸ: {order['delivery_address']}. {mode}. ಕರೆ ಪ್ರಾರಂಭಿಸುವ ಮೊದಲು ದೃಢೀಕರಿಸಿ."
    mode = (
        "Check prices and availability only; do not place an order"
        if order["order_mode"] == "quote_only"
        else f"Order only within an all-inclusive total of INR {limit}"
    )
    return f"Call {supplier}: {items}. Delivery: {order['delivery_window']}, {order['delivery_address']}. {mode}. Confirm before starting the call."


def user_data(order: dict, call_id: str) -> dict:
    return {
        "request_id": call_id,
        "shop_name": order["shop_name"],
        "owner_name": order["owner_name"],
        "supplier_name": order["supplier"]["name"],
        "order_items": json.dumps(order["items"], ensure_ascii=False),
        "delivery_address": order["delivery_address"],
        "delivery_window": order["delivery_window"],
        "special_instructions": order["special_instructions"],
        "original_request": json.dumps(order.get("original_transcript", ""), ensure_ascii=False),
        "call_purpose": order.get("call_purpose", "supply_order"),
        "conversation_style": order.get("conversation_style", "reviewed"),
        "order_mode": order["order_mode"],
        "max_total_inr": order["max_total_inr"] or (
            "Not specified" if order.get("conversation_style") == "brief_order"
            else "Not authorized; quote only"
        ),
    }


def create_app(settings: Settings | None = None, transport=None) -> FastAPI:
    config = settings or Settings()
    store = Store(config.database_target)
    default_supplier = (
        store.ensure_configured_supplier({
            "name": config.supplier_name or "Default supplier",
            "phone": config.supplier_phone_number, "language": "hi", "aliases": [],
        })
        if config.supplier_phone_number else None
    )
    outbox = NotificationStore(config.database_target)
    campaigns = CampaignStore(config.database_target)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(
            transport=transport, timeout=30, follow_redirects=False
        ) as client:
            app.state.http = client
            telegram.http = client
            worker = asyncio.create_task(telegram.run())
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
                await asyncio.to_thread(close_pools)

    app = FastAPI(
        title="Operator OS — supplier calling",
        version="0.1.0",
        lifespan=lifespan,
        description="Single-shop pilot. Review a request, then explicitly start one supplier call. "
        "Demo calls are simulated. Device speech and request understanding use your OpenAI API key.",
    )
    app.state.store = store
    app.state.settings = config
    telegram = TelegramService(config, None, outbox, campaigns)
    app.state.telegram = telegram
    app.state.notifications = outbox
    app.state.campaigns = campaigns
    app.state.supplier_reminders = telegram.suppliers

    @app.exception_handler(ProviderError)
    async def provider_error(request: Request, exc: ProviderError):
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    @app.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(DatabaseError)
    async def database_error(request: Request, exc: DatabaseError):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    async def authorized(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(auth_scheme)],
    ):
        if (
            not config.operator_api_key
            or config.operator_api_key == "replace-with-a-long-random-device-key"
        ):
            raise ConfigurationError("Set a unique OPERATOR_API_KEY before using this service.")
        if credentials is None or not hmac.compare_digest(
            credentials.credentials.encode(), config.operator_api_key.encode()
        ):
            raise HTTPException(
                401, "Invalid device API key.", headers={"WWW-Authenticate": "Bearer"}
            )

    api = APIRouter(prefix="/v1", dependencies=[Depends(authorized)])

    def calling_client() -> BolnaClient:
        return BolnaClient(app.state.http, config.bolna_api_key)

    def speech_client() -> OpenAISpeech:
        return OpenAISpeech(
            app.state.http,
            config.openai_api_key,
            transcription_model=config.openai_transcription_model,
            speech_model=config.openai_speech_model,
            voice=config.openai_speech_voice,
        )

    def get_order(order_id: str) -> dict:
        order = store.order(order_id)
        if order is None:
            raise HTTPException(404, "Order draft not found.")
        return order

    def get_call(call_id: str) -> dict:
        call = store.call(call_id)
        if call is None:
            raise HTTPException(404, "Call not found.")
        return call

    def call_response(call: dict, order: dict | None = None) -> dict:
        reviewed = order if order is not None else get_order(call["order_id"])
        return present_call(call, reviewed)

    async def assess_completed(call: dict, order: dict) -> dict:
        transcript = call.get("transcript")
        if (
            call["mode"] != "live"
            or call["status"] != "completed"
            or not isinstance(transcript, str)
            or not transcript.strip()
        ):
            return call
        fingerprint = input_hash(call, order)
        claimed, owns = await asyncio.to_thread(
            store.claim_assessment, call["id"], fingerprint, transcript
        )
        if not owns:
            return claimed
        try:
            outcome = await CallAssessor(
                app.state.http, config.openai_api_key, config.openai_model
            ).assess(transcript, order)
        except asyncio.CancelledError:
            await asyncio.shield(
                asyncio.to_thread(
                    store.finish_assessment,
                    call["id"],
                    fingerprint,
                    empty_outcome(reason="assessment_interrupted"),
                )
            )
            raise
        return await asyncio.to_thread(store.finish_assessment, call["id"], fingerprint, outcome)

    async def limited_body(request: Request, limit: int) -> bytes:
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                raise HTTPException(413, "Request body is too large.")
        return bytes(body)

    async def transcribe(request: Request, language: Language) -> dict:
        audio = await limited_body(request, config.max_audio_bytes)
        return await speech_client().transcribe(
            audio,
            "command.wav",
            request.headers.get("content-type", ""),
            language,
        )

    async def propose(text: str, language: Language) -> dict:
        parser = IntentParser(app.state.http, config.openai_api_key, model=config.openai_model)
        try:
            proposal = await parser.parse(
                text, language, await asyncio.to_thread(store.suppliers),
                default_supplier_id=default_supplier["id"] if default_supplier else None,
            )
        except ValueError:
            raise HTTPException(
                422, "Use a non-empty request in English, Hindi, or Kannada."
            ) from None
        return {
            "transcript": text,
            "language": language,
            "proposal": proposal,
            "ready_for_review": bool(
                proposal.get("supplier_id")
                and proposal.get("items")
                and not proposal.get("clarification")
            ),
            "call_started": False,
        }

    async def apply_authoritative(call: dict, execution_id: str, *, recovering=False) -> dict:
        execution = await calling_client().get_execution(execution_id)
        order = await asyncio.to_thread(get_order, call["order_id"])
        if execution.get("agent_id") != call["agent_id"]:
            raise Conflict("Execution belongs to a different agent.")
        telephony = execution.get("telephony_data") or {}
        context = execution.get("context_details") or {}
        if not isinstance(telephony, dict) or not isinstance(context, dict):
            raise ProviderError("Bolna returned invalid execution metadata.")
        recipient_data = context.get("recipient_data") or {}
        if not isinstance(recipient_data, dict):
            raise ProviderError("Bolna returned invalid execution context.")
        phone = execution.get("user_number") or telephony.get("to_number")
        if phone != order["supplier"]["phone"]:
            raise Conflict("Execution destination does not match the reviewed supplier.")
        for field, limit in (("transcript", 200_000), ("summary", 20_000)):
            value = execution.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                raise ProviderError("Bolna returned invalid call report data.")
        if recovering:
            reference = recipient_data.get("request_id")
            if reference != call["id"]:
                raise Conflict("Execution request reference does not match this call.")
            await asyncio.to_thread(store.attach_execution, call["id"], execution_id)
        # Only authenticated provider data is assessed. Summaries/extracted fields
        # are displayed as reports and never independently prove acceptance.
        updated = await asyncio.to_thread(store.apply_execution, call["id"], execution)
        assessed = await assess_completed(updated, order)
        return call_response(assessed, order)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @api.get("/capabilities")
    async def capabilities():
        return {
            "mode": config.operator_mode,
            "merchant_name": config.merchant_name,
            "database": {
                "provider": "supabase_postgres" if is_postgres(config.database_target) else "sqlite"
            },
            "languages": {"en": "English", "hi": "हिन्दी", "kn": "ಕನ್ನಡ"},
            "device_stt": {
                "provider": "openai",
                "model": config.openai_transcription_model,
                "configured": bool(config.openai_api_key),
            },
            "assistant": {
                "provider": "openai",
                "model": config.openai_model,
                "configured": bool(config.openai_api_key),
            },
            "device_tts": {
                "provider": "openai",
                "model": config.openai_speech_model,
                "voice": config.openai_speech_voice,
                "configured": bool(config.openai_api_key),
            },
            "calls": {
                "provider": "bolna",
                "speech_provider": "openai_realtime",
                "configured": bool(config.bolna_api_key and config.bolna_agent_id),
                "direct_context": True,
                "default_supplier": {
                    "configured": default_supplier is not None,
                    "id": default_supplier["id"] if default_supplier else None,
                    "name": default_supplier["name"] if default_supplier else None,
                },
            },
            "telegram": {
                "provider": "telegram",
                "enabled": config.telegram_enabled,
                "configured": config.telegram_configured,
                "customer_opt_in_required": True,
                "supplier_reminders_enabled": config.telegram_supplier_reminders_enabled,
                "supplier_opt_in_required": True,
            },
            "audio_format": "16 kHz mono 16-bit PCM WAV",
            "synthesized_audio_format": "24 kHz mono 16-bit PCM WAV",
            "max_audio_bytes": config.max_audio_bytes,
            "note": "Configured means keys are present; provider access has not been verified.",
        }

    @api.get("/suppliers")
    def suppliers():
        return store.suppliers()

    @api.post("/suppliers", status_code=201)
    def add_supplier(supplier: SupplierInput):
        return store.add_supplier(supplier.model_dump(mode="json"))

    @api.post("/commands/text")
    async def text_command(command: TextCommand):
        return await propose(command.text, command.language)

    @api.post("/dashboard/ask", response_model=DashboardAnswer)
    async def dashboard_ask(request: Request, response: Response):
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
        ):
            raise HTTPException(415, "Dashboard questions require application/json.")
        raw = await limited_body(request, MAX_DASHBOARD_REQUEST_BYTES)
        try:
            command = DashboardAsk.model_validate_json(raw)
        except (ValueError, ValidationError):
            raise HTTPException(
                422,
                "The dashboard question or snapshot is invalid. Refresh the dashboard and try again.",
            ) from None
        response.headers["Cache-Control"] = "no-store"
        return await DashboardAssistant(
            app.state.http, config.openai_api_key, config.openai_model
        ).ask(command)

    @api.post("/commands/audio")
    async def audio_command(request: Request, language: Language = "hi"):
        result = await transcribe(request, language)
        return await propose(result["text"], result["language"])

    @api.post("/speech/transcribe")
    async def speech_transcribe(request: Request, language: Language = "hi"):
        return await transcribe(request, language)

    @api.post("/speech/synthesize", response_class=Response)
    async def speech_synthesize(command: SpeechRequest):
        audio = await speech_client().synthesize(
            command.text,
            command.language,
        )
        return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @api.post("/orders", status_code=201)
    def create_order(
        order: OrderInput,
        idempotency_key: Annotated[str | None, Header(min_length=8, max_length=128)] = None,
    ):
        supplier = store.supplier(order.supplier_id)
        if supplier is None:
            raise HTTPException(404, "Choose a supplier from the saved address book.")
        saved = store.add_order(order.model_dump(mode="json"), supplier, key=idempotency_key)
        return saved | {"readback": order_readback(saved)}

    def save_brief(
        brief: CallBriefInput, supplier: dict, key: str | None,
        conversation_style: str | None = None,
    ) -> dict:
        data = brief.model_dump(mode="json") | {
            "supplier_id": supplier["id"], "call_purpose": "conversation",
            "items": [], "delivery_address": "", "delivery_window": "",
            "special_instructions": "", "order_mode": "quote_only", "max_total_inr": None,
        }
        if conversation_style is not None:
            # A retry keeps the original call protocol as well as its text and
            # destination. Deploying a new prompt must not rewrite an old request.
            previous = store.order_for_key(key) if key else None
            style = previous.get("conversation_style") if previous else conversation_style
            if style is not None:
                data["conversation_style"] = style
        return store.add_order(data, supplier, key=key)

    @api.post("/call-briefs", status_code=201)
    async def create_brief(
        brief: CallBriefInput,
        idempotency_key: Annotated[str | None, Header(min_length=8, max_length=128)] = None,
    ):
        supplier_id = brief.supplier_id
        if supplier_id is None:
            proposal = await propose(brief.original_transcript, brief.language)
            supplier_id = proposal["proposal"].get("supplier_id")
        supplier = await asyncio.to_thread(store.supplier, supplier_id) if supplier_id else None
        if supplier is None:
            raise HTTPException(422, "Choose the intended saved supplier before calling.")
        saved = await asyncio.to_thread(save_brief, brief, supplier, idempotency_key)
        return saved | {"readback": order_readback(saved)}

    @api.get("/orders/{order_id}")
    def read_order(order_id: str):
        order = get_order(order_id)
        return order | {"readback": order_readback(order)}

    @api.post("/orders/{order_id}/call")
    async def start_call(
        order_id: str,
        confirmation: ConfirmCall,
        idempotency_key: Annotated[str, Header(min_length=8, max_length=128)],
    ):
        if (
            confirmation.expected_mode is not None
            and confirmation.expected_mode != config.operator_mode
        ):
            raise Conflict(
                "Calling mode changed. Review the current demo/live mode before confirming again."
            )
        order = await asyncio.to_thread(get_order, order_id)
        if config.operator_mode == "live" and not (config.bolna_api_key and config.bolna_agent_id):
            raise ConfigurationError("Live calling requires BOLNA_API_KEY and BOLNA_AGENT_ID.")
        call, created = await asyncio.to_thread(
            store.reserve,
            order_id,
            idempotency_key,
            config.operator_mode,
            config.bolna_agent_id,
        )
        if not created:
            return call_response(call, order)
        if config.operator_mode == "demo":
            simulated = await asyncio.to_thread(
                store.update_call,
                call["id"],
                {
                    "status": "completed",
                    "execution_id": f"demo-{uuid4()}",
                    "summary": "SIMULATION ONLY. Request processed locally. No supplier was called and no order was placed.",
                },
                "demo_completed",
            )
            return call_response(simulated, order)
        try:
            execution_id = await calling_client().start_call(
                config.bolna_agent_id,
                order["supplier"]["phone"],
                user_data(order, call["id"]),
                order["language"],
                config.bolna_from_phone_number or None,
            )
        except ProviderError as exc:
            failed = await asyncio.to_thread(
                store.finish_dispatch, call["id"], error=str(exc), ambiguous=exc.ambiguous
            )
            return call_response(failed, order)
        except asyncio.CancelledError:
            await asyncio.shield(
                asyncio.to_thread(
                    store.finish_dispatch,
                    call["id"],
                    error="Dispatch was interrupted. Check the call record and reconcile before another call.",
                    ambiguous=True,
                )
            )
            raise
        dispatched = await asyncio.to_thread(
            store.finish_dispatch, call["id"], execution_id=execution_id
        )
        return call_response(dispatched, order)

    @api.post("/voice-calls")
    async def voice_call(
        command: VoiceCallInput,
        idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9_-]{8,128}$")],
    ):
        if command.expected_mode != config.operator_mode:
            raise Conflict("Calling mode changed. Check the current mode before retrying this voice request.")
        if default_supplier is None:
            raise ConfigurationError("Set SUPPLIER_PHONE_NUMBER before using direct supplier calls.")
        brief = CallBriefInput(**command.model_dump(exclude={"expected_mode"}))
        saved = await asyncio.to_thread(
            save_brief, brief, default_supplier, "voice:" + idempotency_key, "brief_order",
        )
        # An explicit voice call command authorizes this dispatch. There is no
        # additional form/checkbox, but immutable context and at-most-once call
        # reservation are identical to the reviewed order path.
        call = await start_call(
            saved["id"], ConfirmCall(confirmed=True, expected_mode=command.expected_mode),
            "voice:" + idempotency_key,
        )
        return {"order": saved | {"readback": order_readback(saved)}, "call": call}

    @api.get("/voice-calls/{request_key}")
    def recover_voice_call(
        request_key: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{8,128}$")],
    ):
        order = store.order_for_key("voice:" + request_key)
        if order is None:
            raise HTTPException(404, "Voice call request not found.")
        call = store.call_for_order(order["id"])
        return {
            "order": order | {"readback": order_readback(order)},
            "call": call_response(call, order) if call else None,
        }

    @api.get("/calls")
    def calls():
        return [call_response(call) for call in store.calls()]

    @api.get("/calls/{call_id}")
    def read_call(call_id: str):
        return call_response(get_call(call_id))

    @api.get("/calls/{call_id}/events")
    def call_events(call_id: str):
        get_call(call_id)
        return store.events(call_id)

    @api.post("/calls/{call_id}/refresh")
    async def refresh(call_id: str):
        call = await asyncio.to_thread(get_call, call_id)
        if call["mode"] == "demo":
            return await asyncio.to_thread(call_response, call)
        if not call["execution_id"]:
            raise Conflict("Dispatch is unresolved. Check Bolna before reconciling; do not redial.")
        return await apply_authoritative(call, call["execution_id"])

    @api.post("/calls/{call_id}/reconcile")
    async def reconcile(call_id: str, body: ReconcileRequest):
        call = await asyncio.to_thread(get_call, call_id)
        if call["mode"] != "live" or call["status"] not in {"submitting", "dispatch_unknown"}:
            raise Conflict("Only unresolved live dispatches can be reconciled.")
        return await apply_authoritative(call, str(body.execution_id), recovering=True)

    @app.post("/webhooks/bolna")
    async def webhook(request: Request):
        secret = request.headers.get("X-Bolna-Webhook-Secret", "")
        if not config.bolna_webhook_secret or not hmac.compare_digest(
            secret.encode(),
            config.bolna_webhook_secret.encode(),
        ):
            raise HTTPException(401, "Invalid webhook secret.")
        raw = await limited_body(request, 1_000_000)
        try:
            payload = json.loads(raw)
            execution_id = payload.get("id") if isinstance(payload, dict) else None
            if not isinstance(execution_id, str) or len(execution_id) > 100:
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(422, "Webhook must contain an execution id.") from None
        call = await asyncio.to_thread(store.by_execution, execution_id)
        if call is None or call["mode"] != "live":
            return {"accepted": True, "applied": False}
        # Never trust a webhook's transcript/status. Fetch from Bolna using our own key.
        await apply_authoritative(call, execution_id)
        return {"accepted": True, "applied": True}

    api.include_router(telegram_router(config, outbox, campaigns, telegram))
    app.include_router(api)
    return app
