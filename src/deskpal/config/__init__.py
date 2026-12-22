"""TOML configuration with environment overrides; loading has no I/O side effects."""

import math
import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values

from deskpal._limits import DEFAULT_TOOL_STEPS, DEFAULT_WORKSPACE_BYTES


DEEPSEEK_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"
DEEPSEEK_KEY_ENV = "DEEPSEEK_API_KEY"


def deepseek_connection() -> dict[str, str]:
    """The production connection, shared by initial setup and desktop settings."""
    return {"provider": "deepseek", "base_url": DEEPSEEK_URL, "model": DEEPSEEK_MODEL,
            "api_key_env": DEEPSEEK_KEY_ENV, "execution_location": "cloud", "protocol": "responses"}


def legacy_connection(raw: Mapping[str, Any]) -> bool:
    # Old files could omit the address, which used to mean api.openai.com.
    # Never reinterpret a credential saved for that implicit destination.
    return raw.get("provider") == "openai" or (
        "provider" not in raw and bool({"credential_ref", "api_key_env", "model", "base_url"} & raw.keys()))


def deepseek_endpoint(url: str) -> bool:
    return url.rstrip("/").lower() in {DEEPSEEK_URL, DEEPSEEK_URL + ":443",
                                       DEEPSEEK_URL + "/v1", DEEPSEEK_URL + ":443/v1"}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "deepseek"
    model: str = DEEPSEEK_MODEL
    base_url: str = DEEPSEEK_URL
    api_key_env: str = DEEPSEEK_KEY_ENV
    timeout_seconds: float = 30.0
    api_key: str = field(default="", repr=False)
    expression_output_format: str = "prompt"
    credential_ref: str = ""
    execution_location: str = "cloud"
    protocol: str = "responses"
    credential_mode: str = "system_vault"
    request_use_default: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.expression_output_format, str) or self.expression_output_format not in ("prompt", "json_object"):
            raise ConfigError("llm.expression_output_format must be prompt or json_object")
        if self.execution_location not in {"cloud", "local"} or self.protocol != "responses":
            raise ConfigError("LLM location or protocol is unsupported")
        if self.credential_mode not in {"system_vault", "environment", "none"}:
            raise ConfigError("LLM credential mode is unsupported")
        if type(self.request_use_default) is not bool:
            raise ConfigError("llm.request_use_default must be a boolean")
        if self.provider != "offline" and self.execution_location == "cloud" and self.credential_mode == "none":
            raise ConfigError("Cloud Responses connections require credentials")

    @property
    def is_cloud(self) -> bool:
        return self.provider in {"deepseek", "openai"} and self.execution_location == "cloud"

    @property
    def supported(self) -> bool:
        return (self.is_cloud and self.protocol == "responses" and self.model == DEEPSEEK_MODEL
                and deepseek_endpoint(self.base_url))

    @property
    def ready(self) -> bool:
        return self.provider == "offline" or (self.supported and bool(self.api_key.strip()))

    @property
    def credential_source(self) -> str:
        return self.credential_mode if self.api_key else "none" if self.credential_mode == "none" else "missing"


@dataclass(frozen=True)
class SandboxConfig:
    workspace_dir: Path = Path("workspace")
    max_file_bytes: int = DEFAULT_WORKSPACE_BYTES


@dataclass(frozen=True)
class StorageConfig:
    data_dir: Path = Path("data")


@dataclass(frozen=True)
class AgentConfig:
    max_tool_steps: int = DEFAULT_TOOL_STEPS


@dataclass(frozen=True)
class SchedulingConfig:
    poll_interval_seconds: float = 1.0


@dataclass(frozen=True)
class ScreenshotConfig:
    max_pixels: int = 16_000_000


@dataclass(frozen=True)
class MemoryConfig:
    mode: str = "automatic"
    embedding_provider: str = "disabled"
    model_cache_dir: Path = Path("data/models/fastembed")
    max_context_bytes: int = 8000
    max_candidates: int = 5
    semantic_threshold: float = 0.55
    evaluation_timeout_seconds: float = 120.0
    evaluation_max_output_tokens: int = 16384


@dataclass(frozen=True)
class WorkflowConfig:
    queue_capacity: int = 100
    request_max_bytes: int = 65536
    plan_max_bytes: int = 262144
    result_max_bytes: int = 262144
    shutdown_timeout_seconds: float = 5.0


@dataclass(frozen=True)
class ProactiveConfig:
    enabled: bool = True
    poll_interval_seconds: float = 1.0
    event_batch_size: int = 100
    max_proposals_per_poll: int = 10
    proposal_ttl_seconds: int = 86400
    quiet_start: str = "22:00"
    quiet_end: str = "08:00"
    timezone: str = "Asia/Shanghai"


@dataclass(frozen=True)
class AppConfig:
    llm: LLMConfig = field(default_factory=LLMConfig)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    scheduling: SchedulingConfig = field(default_factory=SchedulingConfig)
    screenshot: ScreenshotConfig = field(default_factory=ScreenshotConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    configuration_revision: str = "missing"


def load_config(path: str | Path | None = None, *, environ: Mapping[str, str] | None = None,
                provider_override: str | None = None, allow_missing: bool = False) -> AppConfig:
    """Priority: process environment > sibling .env > TOML > defaults.

    An explicit environ mapping is hermetic: no .env file is read. Environment
    files are parsed literally and never mutate the process environment.
    Explicit local management can override only provider selection, preserving
    storage/env settings while requiring no API credential or network.
    """
    raw: dict[str, Any] = {}
    configuration_revision = "missing"
    root = Path.cwd()
    if path is not None:
        config_path = Path(path).expanduser().resolve()
        root = config_path.parent
        try:
            with config_path.open("rb") as stream:
                content = stream.read()
                raw = tomllib.loads(content.decode("utf-8"))
                configuration_revision = hashlib.sha256(content).hexdigest()
        except FileNotFoundError:
            if not allow_missing:
                raise ConfigError("Cannot read valid TOML configuration") from None
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError("Cannot read valid TOML configuration") from exc

    env: Mapping[str, str]
    if environ is not None:
        env = environ
    else:
        env_file = root / ".env"
        file_values: dict[str, str] = {}
        try:
            if env_file.is_file():
                file_values = {
                    key: value for key, value in dotenv_values(
                        env_file, interpolate=False, encoding="utf-8"
                    ).items() if value is not None
                }
        except (OSError, UnicodeError):
            raise ConfigError("Cannot read local environment configuration") from None
        env = {**file_values, **os.environ}

    sections: dict[str, dict[str, Any]] = {}
    for name in ("llm", "sandbox", "storage", "agent", "scheduling", "screenshot", "memory",
                 "workflow", "proactive"):
        section = raw.get(name, {})
        if not isinstance(section, dict):
            raise ConfigError(f"Configuration section {name} must be a table")
        sections[name] = section
    for name, allowed in (
        ("workflow", WorkflowConfig.__dataclass_fields__),
        ("proactive", ProactiveConfig.__dataclass_fields__),
    ):
        if set(sections[name]) - set(allowed):
            raise ConfigError(f"Configuration section {name} contains unsupported settings")
    if any(key.lower() in {"api_key", "token", "secret", "authorization"} for key in sections["llm"]):
        raise ConfigError("API credentials are allowed only in environment variables")

    def value(section: str, key: str, default: Any, env_key: str) -> Any:
        return env.get(env_key, sections[section].get(key, default))

    def string(section: str, key: str, default: str, env_key: str) -> str:
        result = value(section, key, default, env_key)
        if not isinstance(result, str):
            raise ConfigError(f"{section}.{key} must be a string")
        return result.strip()

    def positive_number(section: str, key: str, default: Any, env_key: str, integer: bool = False) -> Any:
        raw_value = value(section, key, default, env_key)
        result: int | float
        try:
            if isinstance(raw_value, bool):
                raise ValueError
            if integer:
                if isinstance(raw_value, float):
                    raise ValueError
                result = int(raw_value)
            else:
                result = float(raw_value)
            if result <= 0 or not math.isfinite(result):
                raise ValueError
            return result
        except (TypeError, ValueError, OverflowError):
            raise ConfigError(f"{section}.{key} must be a positive {'integer' if integer else 'number'}") from None

    def directory(section: str, key: str, default: str, env_key: str) -> Path:
        text = string(section, key, default, env_key)
        if not text:
            raise ConfigError(f"{section}.{key} must not be empty")
        candidate = Path(text).expanduser()
        return (candidate if candidate.is_absolute() else root / candidate).resolve()

    def bounded_number(section: str, key: str, default: int | float,
                       maximum: int | float, *, integer: bool = False) -> Any:
        env_key = f"DESKPAL_{section.upper()}_{key.upper()}"
        candidate = value(section, key, default, env_key)
        # TOML values are typed; only environment variables may contain numbers as text.
        if env_key not in env and (isinstance(candidate, bool) or not isinstance(candidate, (int, float))):
            raise ConfigError(f"{section}.{key} must be a {'integer' if integer else 'number'}")
        result = positive_number(section, key, default, env_key, integer)
        if result > maximum:
            raise ConfigError(f"{section}.{key} must not exceed {maximum}")
        return result

    def proactive_boolean() -> bool:
        env_key = "DESKPAL_PROACTIVE_ENABLED"
        candidate = value("proactive", "enabled", True, env_key)
        if env_key in env:
            if isinstance(candidate, str) and candidate.strip().lower() in {"true", "false"}:
                return candidate.strip().lower() == "true"
        elif isinstance(candidate, bool):
            return candidate
        raise ConfigError("proactive.enabled must be a boolean (true or false)")

    workflow = WorkflowConfig(
        queue_capacity=bounded_number("workflow", "queue_capacity", 100, 10000, integer=True),
        request_max_bytes=bounded_number("workflow", "request_max_bytes", 65536, 16777216, integer=True),
        plan_max_bytes=bounded_number("workflow", "plan_max_bytes", 262144, 16777216, integer=True),
        result_max_bytes=bounded_number("workflow", "result_max_bytes", 262144, 16777216, integer=True),
        shutdown_timeout_seconds=bounded_number("workflow", "shutdown_timeout_seconds", 5.0, 60),
    )
    quiet_start = string("proactive", "quiet_start", "22:00", "DESKPAL_PROACTIVE_QUIET_START")
    quiet_end = string("proactive", "quiet_end", "08:00", "DESKPAL_PROACTIVE_QUIET_END")
    for key, clock in (("quiet_start", quiet_start), ("quiet_end", quiet_end)):
        if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock) is None:
            raise ConfigError(f"proactive.{key} must use HH:MM in 24-hour time")
    timezone = string("proactive", "timezone", "Asia/Shanghai", "DESKPAL_PROACTIVE_TIMEZONE")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError("proactive.timezone must name an available IANA timezone") from None
    proactive = ProactiveConfig(
        enabled=proactive_boolean(),
        poll_interval_seconds=bounded_number("proactive", "poll_interval_seconds", 1.0, 60),
        event_batch_size=bounded_number("proactive", "event_batch_size", 100, 100, integer=True),
        max_proposals_per_poll=bounded_number("proactive", "max_proposals_per_poll", 10, 10, integer=True),
        proposal_ttl_seconds=bounded_number("proactive", "proposal_ttl_seconds", 86400, 2592000, integer=True),
        quiet_start=quiet_start, quiet_end=quiet_end, timezone=timezone,
    )

    legacy = legacy_connection(sections["llm"]) or (
        env.get("DESKPAL_LLM_PROVIDER") == "openai" and not sections["llm"])
    default_url = "https://api.openai.com/v1" if legacy else DEEPSEEK_URL
    provider = string("llm", "provider", "deepseek", "DESKPAL_LLM_PROVIDER")
    if provider_override is not None:
        if not isinstance(provider_override, str) or provider_override not in {"offline", "deepseek", "openai"}:
            raise ConfigError("Provider override must be offline or deepseek")
        provider = provider_override
    model = string("llm", "model", "" if legacy else DEEPSEEK_MODEL, "DESKPAL_LLM_MODEL")
    base_url = string("llm", "base_url", default_url, "DESKPAL_LLM_BASE_URL").rstrip("/")
    api_key_env = string("llm", "api_key_env", "OPENAI_API_KEY" if legacy else DEEPSEEK_KEY_ENV, "DESKPAL_LLM_API_KEY_ENV")
    expression_output_format = string("llm", "expression_output_format", "prompt", "DESKPAL_LLM_EXPRESSION_OUTPUT_FORMAT")
    if expression_output_format not in ("prompt", "json_object"):
        raise ConfigError("llm.expression_output_format must be prompt or json_object")
    if provider not in {"offline", "deepseek", "openai"}:
        raise ConfigError("llm.provider must be offline or deepseek")
    if not api_key_env:
        raise ConfigError("llm.api_key_env must not be empty")
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", api_key_env) is None:
        raise ConfigError("llm.api_key_env must name a valid environment variable, not a credential")
    credential_ref = string("llm", "credential_ref", "", "DESKPAL_LLM_CREDENTIAL_REF")
    location = string("llm", "execution_location", "cloud", "DESKPAL_LLM_EXECUTION_LOCATION")
    protocol = string("llm", "protocol", "responses", "DESKPAL_LLM_PROTOCOL")
    # Legacy explicit providers retain their chosen source; new installations use
    # the vault. Source selection never silently falls through to another source.
    legacy_mode = "system_vault"
    if (provider != "offline" and "credential_mode" not in sections["llm"]
            and "DESKPAL_LLM_CREDENTIAL_MODE" not in env):
        if legacy and ("provider" in sections["llm"] or "DESKPAL_LLM_PROVIDER" in env):
            legacy_mode = "environment" if not credential_ref or env.get(api_key_env, "").strip() else "system_vault"
        elif not credential_ref and env.get(api_key_env, "").strip():
            legacy_mode = "environment"
    credential_mode = string("llm", "credential_mode", legacy_mode, "DESKPAL_LLM_CREDENTIAL_MODE")
    request_use = value("llm", "request_use_default", True, "DESKPAL_LLM_REQUEST_USE_DEFAULT")
    if "DESKPAL_LLM_REQUEST_USE_DEFAULT" in env and isinstance(request_use, str):
        if request_use.lower() not in {"true", "false"}:
            raise ConfigError("llm.request_use_default must be a boolean")
        request_use = request_use.lower() == "true"
    configured_url = str(sections["llm"].get("base_url", default_url))
    connection = LLMConfig(provider, model, base_url, api_key_env,
                           positive_number("llm", "timeout_seconds", 30.0, "DESKPAL_LLM_TIMEOUT_SECONDS"),
                           expression_output_format=expression_output_format, credential_ref=credential_ref,
                           execution_location=location, protocol=protocol, credential_mode=credential_mode,
                           request_use_default=request_use)
    if connection.supported:
        if not deepseek_endpoint(configured_url) and (sections["llm"] or credential_ref):
            raise ConfigError("Credential target changed; configure a new credential for this endpoint")
        # Legacy protocol labels and /v1 aliases resolve to the same production endpoint.
        connection = replace(connection, provider="deepseek")
        base_url = DEEPSEEK_URL
    api_key = env.get(api_key_env, "") if connection.supported and credential_mode == "environment" else ""
    if credential_ref:
        from deskpal.credentials import WindowsCredentialStore
        if not WindowsCredentialStore.valid_ref(credential_ref):
            raise ConfigError("llm.credential_ref must name a Deskpal credential")
        if connection.supported and credential_mode == "system_vault" and environ is None:
            from deskpal.credentials import CredentialStoreError
            try:
                api_key = WindowsCredentialStore().read(credential_ref) or ""
            except CredentialStoreError:
                # Configuration remains browsable/editable while this source is
                # unavailable; request admission checks ready before execution.
                api_key = ""
    if provider != "offline":
        from deskpal.llm.url_policy import validate_connection_url
        from deskpal.llm.errors import LLMError
        try:
            base_url = validate_connection_url(base_url, location)
        except LLMError:
            raise ConfigError("LLM endpoint is invalid for its execution location") from None
    poll_interval = positive_number(
        "scheduling", "poll_interval_seconds", 1.0, "DESKPAL_SCHEDULING_POLL_INTERVAL_SECONDS")
    if poll_interval > 60:
        raise ConfigError("scheduling.poll_interval_seconds must not exceed 60")
    memory_mode = string("memory", "mode", "automatic", "DESKPAL_MEMORY_MODE")
    embedding_provider = string("memory", "embedding_provider", "disabled", "DESKPAL_EMBEDDING_PROVIDER")
    if memory_mode not in {"automatic", "explicit_only", "candidate_review", "paused"}:
        raise ConfigError("memory.mode must be automatic or paused")
    if memory_mode in {"explicit_only", "candidate_review"}:
        memory_mode = "automatic"
    if embedding_provider not in {"disabled", "fastembed"}:
        raise ConfigError("memory.embedding_provider must be disabled or fastembed")
    max_context_bytes = positive_number(
        "memory", "max_context_bytes", 8000, "DESKPAL_MEMORY_MAX_CONTEXT_BYTES", True)
    max_candidates = positive_number("memory", "max_candidates", 5, "DESKPAL_MEMORY_MAX_CANDIDATES", True)
    threshold = positive_number("memory", "semantic_threshold", 0.55, "DESKPAL_MEMORY_SEMANTIC_THRESHOLD")
    evaluation_timeout = positive_number("memory", "evaluation_timeout_seconds", 120.0,
                                         "DESKPAL_MEMORY_EVALUATION_TIMEOUT_SECONDS")
    evaluation_tokens = positive_number("memory", "evaluation_max_output_tokens", 16384,
                                        "DESKPAL_MEMORY_EVALUATION_MAX_OUTPUT_TOKENS", True)
    if max_context_bytes > 65536 or max_candidates > 20 or threshold > 1:
        raise ConfigError("Memory limits must be <=65536 bytes, <=20 candidates, and threshold <=1")
    if evaluation_timeout > 120 or evaluation_tokens > 16384:
        raise ConfigError("Memory evaluation must use <=120 seconds and <=16384 output tokens")
    return AppConfig(
        llm=replace(connection, api_key=api_key, base_url=base_url),
        sandbox=SandboxConfig(directory("sandbox", "workspace_dir", "workspace", "DESKPAL_WORKSPACE_DIR"),
                              positive_number("sandbox", "max_file_bytes", DEFAULT_WORKSPACE_BYTES, "DESKPAL_MAX_FILE_BYTES", True)),
        storage=StorageConfig(directory("storage", "data_dir", "data", "DESKPAL_DATA_DIR")),
        agent=AgentConfig(positive_number("agent", "max_tool_steps", DEFAULT_TOOL_STEPS, "DESKPAL_MAX_TOOL_STEPS", True)),
        scheduling=SchedulingConfig(poll_interval),
        screenshot=ScreenshotConfig(positive_number(
            "screenshot", "max_pixels", 16_000_000, "DESKPAL_SCREENSHOT_MAX_PIXELS", True)),
        memory=MemoryConfig(memory_mode, embedding_provider,
                            directory("memory", "model_cache_dir", "data/models/fastembed", "DESKPAL_MODEL_CACHE_DIR"),
                            max_context_bytes, max_candidates, threshold, evaluation_timeout, evaluation_tokens),
        workflow=workflow,
        proactive=proactive,
        configuration_revision=configuration_revision,
    )


__all__ = ["AppConfig", "LLMConfig", "SandboxConfig", "StorageConfig", "AgentConfig",
           "SchedulingConfig", "ScreenshotConfig", "MemoryConfig", "WorkflowConfig", "ProactiveConfig",
           "ConfigError", "load_config"]

