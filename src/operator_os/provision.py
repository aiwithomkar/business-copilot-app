"""Preview, create or explicitly update the Operator OS supplier assistant."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from pydantic import ValidationError

from operator_os.bolna import (
    LANGUAGES,
    OPENAI_REALTIME_MODEL,
    OPENAI_REALTIME_VOICE,
    BolnaClient,
    build_agent_config,
)
from operator_os.config import Settings
from operator_os.errors import ConfigurationError, ProviderError


def verify_agent_config(agent: dict[str, Any], language: str) -> None:
    """Check the provider's persisted configuration before returning a usable ID.

    Bolna's GET /v2/agent/{id} returns the agent configuration as a flat object.
    retry_config is a per-call option, so it cannot be verified on this object.
    """
    try:
        if language not in LANGUAGES:
            raise ValueError("Calling language must be en, hi, or kn.")
        if agent.get("call_summary_enabled") is not True:
            raise ValueError("Call summaries are not enabled.")
        task = agent["tasks"][0]
        if task.get("task_type") != "conversation":
            raise ValueError("The supplier conversation task is missing.")
        if task["task_config"].get("auto_reschedule") is not False:
            raise ValueError("Automatic call rescheduling is not explicitly disabled.")
        if task["toolchain"].get("execution") != "parallel" or task["toolchain"].get(
            "pipelines"
        ) != [["s2s"]]:
            raise ValueError("The OpenAI speech-to-speech pipeline was not saved.")
        tools_config = task["tools_config"]
        s2s = tools_config["s2s"]
        if s2s.get("provider") != "openai_realtime":
            raise ValueError("The OpenAI realtime speech provider was not saved.")
        provider_config = s2s["provider_config"]
        if (
            provider_config.get("model") != OPENAI_REALTIME_MODEL
            or provider_config.get("voice") != OPENAI_REALTIME_VOICE
        ):
            raise ValueError("The requested OpenAI realtime model and voice were not saved.")
        if any(tools_config.get(key) for key in ("transcriber", "synthesizer", "llm_agent")):
            raise ValueError("The agent still has separate speech or LLM providers configured.")
        if agent.get("agent_welcome_message") != "{{call_welcome_message}}":
            raise ValueError("The dynamic calling greeting was not saved.")
        prompt = agent["agent_prompts"]["task_1"]["system_prompt"]
        if not isinstance(prompt, str) or "{{call_language}}" not in prompt:
            raise ValueError("The dynamic calling language instruction was not saved.")
        expected = build_agent_config(language)
        if prompt != expected["agent_prompts"]["task_1"]["system_prompt"]:
            raise ValueError("The current supplier prompt was not saved. Use --update for an existing agent.")
        for key, value in expected["agent_config"]["tasks"][0]["task_config"].items():
            if task["task_config"].get(key) != value:
                raise ValueError("The supplier hangup and call limits were not saved. Use --update.")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ConfigurationError("Bolna returned an incomplete agent configuration.") from None
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from None


async def create_and_verify(
    settings: Settings,
    config: dict[str, Any],
    language: str,
    reuse_agent_id: str | None = None,
) -> str:
    """Create once; never retry a potentially successful remote write."""
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as http:
        client = BolnaClient(http, settings.bolna_api_key)
        if reuse_agent_id:
            agent_id = _agent_id(reuse_agent_id)
        else:
            try:
                agent_id = await client.create_agent(config)
            except ProviderError:
                # Even a network timeout might have created the resource remotely.
                raise ProviderError(
                    "Agent creation could not be confirmed. Check your Bolna account "
                    "and credentials before repeating --create."
                ) from None
        try:
            saved_agent = await client.get_agent(agent_id)
            verify_agent_config(saved_agent, language)
        except ProviderError as exc:
            state = "already exists" if reuse_agent_id else "was created"
            raise ProviderError(
                f"Agent {agent_id} {state}, but verification failed: {exc} "
                "Inspect this agent in Bolna before repeating --create."
            ) from None
        return agent_id


# GET is flat and includes response-only metadata. PUT replaces configuration,
# so preserve all known editable fields and refuse unrecognized fields rather
# than silently deleting a future setting. Account provider keys are separate.
_CONFIG_FIELDS = frozenset({
    "agent_name", "agent_type", "tasks", "agent_welcome_message", "webhook_url",
    "ingest_source_config", "calling_guardrails", "call_summary_enabled", "telephony_provider",
    "agent_category", "composition_by_language", "custom_analytics", "dispositions",
    "gpt_assistants", "inbound_phone_number", "ingest_lookup_key", "memory_config",
    "parent_agent_id", "restricted", "single_prompt_ui", "sip_header_variables", "sip_headers",
    "source_agent_id", "webhook_config", "webhook_headers",
})
_RESPONSE_FIELDS = frozenset({
    "id", "agent_status", "created_at", "updated_at", "agent_prompts", "created_by", "creation_source",
})


def _editable_agent(agent: dict[str, Any]) -> dict[str, Any]:
    if set(agent) - _CONFIG_FIELDS - _RESPONSE_FIELDS:
        raise ConfigurationError(
            "Bolna returned unfamiliar agent fields. Review its configuration before updating."
        )
    prompts = agent.get("agent_prompts")
    if not isinstance(prompts, dict) or not isinstance(prompts.get("task_1"), dict):
        raise ConfigurationError("The existing agent prompts could not be preserved.")
    return {
        "agent_config": copy.deepcopy({key: agent[key] for key in _CONFIG_FIELDS if key in agent}),
        "agent_prompts": copy.deepcopy(prompts),
    }


def build_agent_update(agent: dict[str, Any], language: str = "hi") -> dict[str, Any]:
    """Merge only managed prompts, welcome, summary and conversation end rules.

    Keep telephony, provider/model/voice settings, webhooks, guardrails, task
    extensions and other prompts intact. Refuse different/multi-task agents.
    """
    wanted = build_agent_config(language)
    payload = _editable_agent(agent)
    config = payload["agent_config"]
    if config.get("agent_name") != wanted["agent_config"]["agent_name"]:
        raise ConfigurationError("Refusing to update an agent that is not the Operator OS supplier assistant.")
    tasks = config.get("tasks")
    if not isinstance(tasks, list) or len(tasks) != 1 or not isinstance(tasks[0], dict):
        raise ConfigurationError("Only the existing single-task supplier assistant can be updated.")
    task_config = tasks[0].get("task_config")
    if not isinstance(task_config, dict):
        raise ConfigurationError("The existing conversation settings could not be preserved.")
    for key in ("agent_welcome_message", "call_summary_enabled"):
        config[key] = wanted["agent_config"][key]
    task_config.update(wanted["agent_config"]["tasks"][0]["task_config"])
    payload["agent_prompts"]["task_1"]["system_prompt"] = wanted["agent_prompts"]["task_1"]["system_prompt"]
    # Validate the merged pipeline before a remote write, including any legacy
    # provider settings that must not be silently migrated by this command.
    verify_agent_config({**config, "agent_prompts": payload["agent_prompts"]}, language)
    return payload


def _contains_config(actual: Any, expected: Any) -> bool:
    """Allow provider-added defaults while checking every field we submitted."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _contains_config(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _contains_config(item, value) for item, value in zip(actual, expected, strict=True)
        )
    return type(actual) is type(expected) and actual == expected


async def update_and_verify(settings: Settings, language: str) -> str:
    """Read/merge/update/read back the configured agent; never create or call."""
    if not settings.bolna_agent_id.strip():
        raise ConfigurationError("BOLNA_AGENT_ID is required for --update.")
    agent_id = _agent_id(settings.bolna_agent_id)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as http:
        client = BolnaClient(http, settings.bolna_api_key)
        original = await client.get_agent(agent_id)
        payload = build_agent_update(original, language)
        # The API documents no conditional-write/ETag contract. Avoid replacing
        # an edit observed since our initial read; do not silently retry it.
        latest = await client.get_agent(agent_id)
        if _editable_agent(latest) != _editable_agent(original):
            raise ConfigurationError("The Bolna agent changed during preparation; no update was sent.")
        try:
            try:
                await client.update_agent(agent_id, payload)
            except ProviderError:
                # PUT may have committed even if its acknowledgement was lost or
                # used an undocumented shape. Never repeat it: only the following
                # authenticated GET can establish that ALL desired fields saved.
                pass
            saved = await client.get_agent(agent_id)
            verify_agent_config(saved, language)
            persisted = {"agent_config": saved, "agent_prompts": saved.get("agent_prompts")}
            if not _contains_config(persisted, payload):
                raise ConfigurationError("The updated configuration did not preserve every submitted setting.")
        except ProviderError:
            raise ProviderError(
                f"Agent {agent_id} update could not be verified. Inspect the agent in Bolna "
                "before repeating --update; it may already have changed. No call was requested."
            ) from None
        return agent_id


async def verify_existing(settings: Settings, language: str) -> str:
    """Read only: verify the managed protocol after an uncertain update."""
    if not settings.bolna_agent_id.strip():
        raise ConfigurationError("BOLNA_AGENT_ID is required for --verify.")
    agent_id = _agent_id(settings.bolna_agent_id)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as http:
        client = BolnaClient(http, settings.bolna_api_key)
        verify_agent_config(await client.get_agent(agent_id), language)
    return agent_id


_ENV_ASSIGNMENT = re.compile(
    r"^(?P<prefix>[ \t]*(?:export[ \t]+)?BOLNA_AGENT_ID[ \t]*=[ \t]*)(?P<value>[^\r\n]*)(?P<ending>\r?\n)?$"
)


def _agent_id(value: str) -> str:
    try:
        return str(UUID(value.strip()))
    except (ValueError, AttributeError):
        raise ConfigurationError("BOLNA_AGENT_ID must be a valid agent UUID.") from None


def _env_value(raw: str) -> tuple[str, str]:
    """Read the ID while preserving its trailing whitespace and inline comment."""
    if raw.startswith(("'", '"')):
        closing = raw.find(raw[0], 1)
        if closing < 0:
            raise ConfigurationError("The BOLNA_AGENT_ID entry in .env has invalid quoting.")
        value, suffix = raw[1:closing], raw[closing + 1 :]
        if suffix.strip() and not suffix.lstrip().startswith("#"):
            raise ConfigurationError("The BOLNA_AGENT_ID entry in .env is invalid.")
        return value.strip(), suffix
    match = re.fullmatch(r"([^#]*?)([ \t]*(?:#.*)?)", raw)
    if not match:
        raise ConfigurationError("The BOLNA_AGENT_ID entry in .env is invalid.")
    return match[1].strip(), match[2]


def _read_env(path: Path) -> tuple[str, str | None]:
    if path.is_symlink():
        raise ConfigurationError("Refusing to replace a symlink .env file.")
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        text = ""
    except (OSError, UnicodeError):
        raise ConfigurationError("Could not read the .env file.") from None
    found: set[str] = set()
    for line in text.splitlines(keepends=True):
        match = _ENV_ASSIGNMENT.fullmatch(line)
        if match:
            value, _ = _env_value(match["value"])
            if value:
                found.add(_agent_id(value))
    if len(found) > 1:
        raise ConfigurationError("The .env file contains conflicting BOLNA_AGENT_ID values.")
    return text, next(iter(found), None)


def save_agent_id(agent_id: str, path: Path = Path(".env")) -> None:
    """Atomically save only the verified agent ID and preserve other .env content."""
    agent_id = _agent_id(agent_id)
    text, existing_id = _read_env(path)
    if existing_id and existing_id != agent_id:
        raise ConfigurationError("Refusing to overwrite a different BOLNA_AGENT_ID in .env.")
    lines = []
    updated = False
    for line in text.splitlines(keepends=True):
        match = _ENV_ASSIGNMENT.fullmatch(line)
        if match:
            _, suffix = _env_value(match["value"])
            line = f"{match['prefix']}{agent_id}{suffix}{match['ending'] or ''}"
            updated = True
        lines.append(line)
    output = "".join(lines)
    if not updated:
        newline = "\r\n" if "\r\n" in text else "\n"
        if output and not output.endswith(("\n", "\r")):
            output += newline
        output += f"BOLNA_AGENT_ID={agent_id}{newline}"
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{path.name}.", dir=path.parent, delete=False
        ) as file:
            temporary_path = Path(file.name)
            os.fchmod(file.fileno(), 0o600)
            file.write(output.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        current_text, _ = _read_env(path)
        if current_text != text:
            raise ConfigurationError(
                "The .env file changed during provisioning; no values were overwritten."
            )
        os.replace(temporary_path, path)
        temporary_path = None
    except OSError:
        raise ConfigurationError("Could not save BOLNA_AGENT_ID to .env.") from None
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Preview the Operator OS Bolna agent. Only --create or --update writes to Bolna."
    )
    parser.add_argument(
        "--save-env",
        action="store_true",
        help="With --create or --update, save the verified agent ID to .env.",
    )
    writes = parser.add_mutually_exclusive_group()
    writes.add_argument(
        "--create",
        action="store_true",
        help="Create and verify an agent in your Bolna account; does not place a call.",
    )
    writes.add_argument(
        "--update", action="store_true",
        help="Update managed supplier prompts/settings on BOLNA_AGENT_ID; preserves telephony and never calls.",
    )
    writes.add_argument(
        "--verify", action="store_true",
        help="Read the configured agent and verify the managed supplier protocol without writing.",
    )
    parser.add_argument(
        "--language",
        choices=sorted(LANGUAGES),
        default="hi",
        help="Default language instruction (default: hi); each call sets its language.",
    )
    args = parser.parse_args(argv)
    if args.save_env and not (args.create or args.update):
        parser.error("--save-env requires --create or --update")
    try:
        settings = Settings()
        if args.verify:
            agent_id = asyncio.run(verify_existing(settings, args.language))
            print(f"BOLNA_AGENT_ID={agent_id}")
            return 0
        config = build_agent_config(
            language=args.language, webhook_url=settings.bolna_webhook_url or None
        )
        if not (args.create or args.update):
            print(json.dumps(config, ensure_ascii=False, indent=2))
            return 0
        existing_id = None
        if args.save_env:
            _, file_id = _read_env(Path(".env"))
            configured_id = (
                _agent_id(settings.bolna_agent_id) if settings.bolna_agent_id.strip() else None
            )
            if configured_id and file_id and configured_id != file_id:
                raise ConfigurationError(
                    "Environment and .env specify conflicting BOLNA_AGENT_ID values."
                )
            existing_id = configured_id or file_id
        if args.update:
            agent_id = asyncio.run(update_and_verify(settings, args.language))
        else:
            agent_id = asyncio.run(create_and_verify(settings, config, args.language, existing_id))
        if args.save_env:
            try:
                save_agent_id(agent_id)
            except ProviderError as exc:
                raise ConfigurationError(
                    f"Agent {agent_id} is verified but was not saved: {exc} "
                    "Retain this agent ID before repeating --create."
                ) from None
        print(f"BOLNA_AGENT_ID={agent_id}")
        return 0
    except ValidationError:
        print("Provisioning failed: check the environment configuration.", file=sys.stderr)
        return 1
    except ProviderError as exc:
        # The provider client only emits sanitized errors, never raw response bodies.
        print(f"Provisioning failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Provisioning interrupted. Check Bolna before repeating --create or --update.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
