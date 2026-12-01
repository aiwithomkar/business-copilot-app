"""Server-side adapters for push-to-talk speech, with no simulated fallback."""

from __future__ import annotations

import base64
import binascii
import io
import wave
from typing import Any

import httpx

from operator_os.errors import ConfigurationError, ProviderError

WISPR_TRANSCRIBE_URL = "https://platform-api.wisprflow.ai/api/v1/dash/api"
SARVAM_SYNTHESIZE_URL = "https://api.sarvam.ai/text-to-speech"
MAX_AUDIO_BYTES = 25_000_000
MAX_AUDIO_SECONDS = 360
MAX_TTS_CHARACTERS = 2500
LANGUAGES = {"en": "en-IN", "hi": "hi-IN", "kn": "kn-IN"}
WAV_CONTENT_TYPES = {
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/vnd.wave",
    "application/octet-stream",
}


def _language_code(language: str) -> str:
    code = language.strip().lower()
    if code in LANGUAGES:
        return code
    for short, regional in LANGUAGES.items():
        if code == regional.lower():
            return short
    raise ProviderError(
        "Supported speech languages are English (en), Hindi (hi), and Kannada (kn).",
        status_code=422,
    )


def _read_wav(audio: bytes) -> tuple[wave._wave_params, bytes]:
    """Read the actual container and frames, including detecting truncated WAVs."""
    with wave.open(io.BytesIO(audio), "rb") as reader:
        params = reader.getparams()
        frames = reader.readframes(params.nframes)
    expected_size = params.nframes * params.nchannels * params.sampwidth
    if params.nframes == 0 or len(frames) != expected_size:
        raise ValueError("Empty or truncated WAV")
    return params, frames


def _validate_input_wav(audio: bytes, content_type: str) -> None:
    if len(audio) > MAX_AUDIO_BYTES:
        raise ProviderError("Audio must be at most 25 MB.", status_code=413)
    media_type = content_type.partition(";")[0].strip().lower()
    if media_type not in WAV_CONTENT_TYPES:
        raise ProviderError("Upload a mono 16 kHz, 16-bit PCM WAV recording.", status_code=415)
    try:
        params, _ = _read_wav(audio)
    except (wave.Error, EOFError, ValueError, OverflowError):
        raise ProviderError(
            "Audio must be a complete, non-empty PCM WAV recording.", status_code=422
        ) from None
    if (
        params.nchannels != 1
        or params.sampwidth != 2
        or params.framerate != 16000
        or params.comptype != "NONE"
    ):
        raise ProviderError(
            "Audio must be mono 16 kHz, 16-bit PCM WAV. Convert it before uploading.",
            status_code=422,
        )
    if params.nframes > params.framerate * MAX_AUDIO_SECONDS:
        raise ProviderError("A recording must be at most six minutes long.", status_code=413)


async def _post_json(
    client: httpx.AsyncClient,
    provider: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    try:
        response = await client.post(
            url, headers=headers, json=payload, timeout=httpx.Timeout(60.0, connect=10.0)
        )
    except httpx.TimeoutException:
        raise ProviderError(
            f"{provider} speech request timed out. Please try again.", status_code=504
        ) from None
    except httpx.RequestError:
        raise ProviderError(
            f"Unable to reach {provider} speech service. Please try again."
        ) from None
    # Upstream bodies can contain request text, audio, or secrets. Never expose them.
    if response.status_code in (401, 403):
        raise ConfigurationError(
            f"{provider} rejected the API credentials or this account does not have API access."
        )
    if response.status_code == 429:
        raise ProviderError(
            f"{provider} speech service is at its usage limit. Please try again later.",
            status_code=503,
        )
    if not response.is_success:
        raise ProviderError(f"{provider} speech request failed. Please try again.")
    try:
        data = response.json()
    except ValueError:
        raise ProviderError(f"{provider} returned an invalid speech response.") from None
    if not isinstance(data, dict):
        raise ProviderError(f"{provider} returned an invalid speech response.")
    return data


class WisprSpeech:
    """Transcribe complete push-to-talk WAVs using the official, gated Flow API."""

    def __init__(self, client: httpx.AsyncClient, api_key: str):
        self.client = client
        self.api_key = api_key.strip()

    async def transcribe(
        self, audio: bytes, filename: str, content_type: str, language: str
    ) -> dict[str, str]:
        if not self.api_key:
            raise ConfigurationError(
                "WISPR_API_KEY is required. Wispr must approve your organization for Flow API access."
            )
        code = _language_code(language)
        _validate_input_wav(audio, content_type)
        # The uploaded filename is metadata only; parse bytes instead of trusting an extension.
        data = await _post_json(
            self.client,
            "Wispr Flow",
            WISPR_TRANSCRIBE_URL,
            {"Authorization": f"Bearer {self.api_key}"},
            {
                "audio": base64.b64encode(audio).decode("ascii"),
                "language": [code],
                "context": {"app": {"name": "Operator OS", "type": "ai"}},
            },
        )
        text = data.get("text")
        detected = data.get("detected_language")
        if not isinstance(text, str) or not text.strip() or not isinstance(detected, str):
            raise ProviderError(
                "Wispr Flow returned no usable transcript. Please record your message again."
            )
        try:
            detected = _language_code(detected)
        except ProviderError:
            raise ProviderError("Wispr Flow returned an unsupported transcript language.") from None
        return {"text": text, "language": detected}


class SarvamSpeech:
    """Synthesize one response as a complete WAV using Sarvam Bulbul v3."""

    def __init__(self, client: httpx.AsyncClient, api_key: str):
        self.client = client
        self.api_key = api_key.strip()

    async def synthesize(self, text: str, language: str) -> bytes:
        if not self.api_key:
            raise ConfigurationError("SARVAM_API_KEY is required for spoken responses.")
        code = _language_code(language)
        if not text.strip():
            raise ProviderError("Speech text cannot be empty.", status_code=422)
        if len(text) > MAX_TTS_CHARACTERS:
            raise ProviderError(
                "A spoken response must be at most 2,500 characters.", status_code=422
            )
        data = await _post_json(
            self.client,
            "Sarvam",
            SARVAM_SYNTHESIZE_URL,
            {"api-subscription-key": self.api_key},
            {
                "text": text,
                "language_code": LANGUAGES[code],
                "model": "bulbul:v3",
                "speaker": "shubh",
                "speech_sample_rate": 16000,
                "output_audio_codec": "wav",
            },
        )
        audios = data.get("audios")
        if not isinstance(audios, list) or len(audios) != 1 or not isinstance(audios[0], str):
            raise ProviderError("Sarvam returned an invalid audio response.")
        try:
            audio = base64.b64decode(audios[0], validate=True)
            params, _ = _read_wav(audio)
            if (
                params.framerate != 16000
                or params.nchannels != 1
                or params.sampwidth != 2
                or params.comptype != "NONE"
            ):
                raise ValueError("Unexpected WAV format")
        except (binascii.Error, wave.Error, EOFError, ValueError, OverflowError):
            raise ProviderError("Sarvam returned invalid WAV audio.") from None
        return audio
