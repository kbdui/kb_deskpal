"""Non-secret first-run configuration, revision checks and explicit repair."""

import copy
import hashlib
import json
import math
import os
import re
import tempfile
import tomllib
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from dotenv import dotenv_values

from deskpal.application.instance import InstanceLock, InstanceLockError
from deskpal.config import (AppConfig, LLMConfig, DEEPSEEK_KEY_ENV, DEEPSEEK_MODEL, DEEPSEEK_URL,
                            deepseek_connection, legacy_connection, load_config)
from deskpal.credentials import CredentialStoreError, WindowsCredentialStore
from deskpal.llm.errors import LLMError
from deskpal.llm.url_policy import validate_base_url
from deskpal.memory.cache_lock import CacheLease, CacheLeaseError

from .cache import _safe
from .errors import MaintenanceError, message_for

def connection_summary(status: Mapping[str, Any], llm: LLMConfig) -> dict[str, Any]:
    """Only non-secret active connection information may reach the settings controls."""
    locked = {field for field, source in status["sources"].items() if source in {"environment", "dotenv"}}
    return {"model": DEEPSEEK_MODEL, "revision": status["revision"],
            "configured": llm.supported and llm.ready, "offline": llm.provider == "offline",
            "unsupported": not llm.supported and llm.provider != "offline",
            "credential_source": llm.credential_source,
            "credential_locked": bool({"credential_mode", "credential_ref"} & locked)
                or (not llm.supported and bool({"provider", "execution_location", "model", "base_url"} & locked))}


FIELDS = {
    "provider": ("llm", "provider", "deepseek", "DESKPAL_LLM_PROVIDER"),
    "execution_location": ("llm", "execution_location", "cloud", "DESKPAL_LLM_EXECUTION_LOCATION"),
    "protocol": ("llm", "protocol", "responses", "DESKPAL_LLM_PROTOCOL"),
    "credential_mode": ("llm", "credential_mode", "system_vault", "DESKPAL_LLM_CREDENTIAL_MODE"),
    "request_use_default": ("llm", "request_use_default", True, "DESKPAL_LLM_REQUEST_USE_DEFAULT"),
    "model": ("llm", "model", DEEPSEEK_MODEL, "DESKPAL_LLM_MODEL"),
    "base_url": ("llm", "base_url", DEEPSEEK_URL, "DESKPAL_LLM_BASE_URL"),
    "api_key_env": ("llm", "api_key_env", DEEPSEEK_KEY_ENV, "DESKPAL_LLM_API_KEY_ENV"),
    "credential_ref": ("llm", "credential_ref", "", "DESKPAL_LLM_CREDENTIAL_REF"),
    "timeout_seconds": ("llm", "timeout_seconds", 30.0, "DESKPAL_LLM_TIMEOUT_SECONDS"),
    "expression_output_format": ("llm", "expression_output_format", "prompt", "DESKPAL_LLM_EXPRESSION_OUTPUT_FORMAT"),
    "workspace_dir": ("sandbox", "workspace_dir", "workspace", "DESKPAL_WORKSPACE_DIR"),
    "data_dir": ("storage", "data_dir", "data", "DESKPAL_DATA_DIR"),
    "memory_mode": ("memory", "mode", "automatic", "DESKPAL_MEMORY_MODE"),
    "embedding_provider": ("memory", "embedding_provider", "disabled", "DESKPAL_EMBEDDING_PROVIDER"),
    "model_cache_dir": ("memory", "model_cache_dir", "data/models/fastembed", "DESKPAL_MODEL_CACHE_DIR"),
}


def _patch(text: str, values: Mapping[str, Any]) -> str:
    """Retain all unrelated source text, including unknown tables and comments.

    Complex quoted/dotted forms are accepted only if a final parsed semantic
    comparison proves the desired change and preservation of every other key.
    """
    original = tomllib.loads(text)
    desired = copy.deepcopy(original)
    for name, value in values.items():
        section, key, _, _ = FIELDS[name]
        desired.setdefault(section, {})[key] = value
    lines = text.splitlines(keepends=True)
    for name, value in values.items():
        section, key, _, _ = FIELDS[name]
        assignment = f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
        begin = None
        end = len(lines)
        for index, line in enumerate(lines):
            match = re.fullmatch(r"\s*\[([A-Za-z_][A-Za-z_0-9]*)\]\s*(?:#.*)?\r?\n?", line)
            if match and match[1] == section:
                begin = index + 1
                end = next((j for j in range(begin, len(lines)) if lines[j].lstrip().startswith("[")), len(lines))
                break
        if begin is None:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.extend([f"\n[{section}]\n", assignment])
            continue
        found = False
        for index in range(begin, end):
            if re.match(r"\s*" + re.escape(key) + r"\s*=", lines[index]):
                stop = index + 1
                while True:
                    try:
                        tomllib.loads("".join(lines[index:stop]))
                        break
                    except tomllib.TOMLDecodeError:
                        if stop >= end:
                            raise MaintenanceError("invalid_config") from None
                        stop += 1
                lines[index:stop] = [assignment]
                found = True
                break
        if not found:
            if end and not lines[end - 1].endswith("\n"):
                lines[end - 1] += "\n"
            lines.insert(end, assignment)
    result = "".join(lines)
    if tomllib.loads(result) != desired:
        raise MaintenanceError("invalid_config")
    return result


class SetupService:
    def __init__(self, config_path: Path) -> None:
        self.config_path = Path(config_path).expanduser().absolute()

    def _read(self) -> tuple[bytes, str]:
        _safe(self.config_path)
        if not self.config_path.exists():
            return b"", "missing"
        if not self.config_path.is_file() or self.config_path.stat().st_size > 1024**2:
            raise MaintenanceError("invalid_config")
        data = self.config_path.read_bytes()
        return data, hashlib.sha256(data).hexdigest()

    def _cleanup_references(self, references: list[str] | None = None) -> list[str]:
        """Persist non-secret deletion intents under the configuration lease.

        An intent may be recorded before publication, but cleanup always excludes
        the current reference. A failed publication can never delete its key.
        """
        path = self.config_path.with_name("." + self.config_path.name + ".credential-cleanup.json")
        _safe(path)
        if references is None:
            if not path.exists():
                return []
            if not path.is_file() or path.stat().st_size > 16384:
                raise MaintenanceError("invalid_config")
            value = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(value, list) or len(value) > 64
                    or not all(WindowsCredentialStore.valid_ref(item) for item in value)):
                raise MaintenanceError("invalid_config")
            return list(dict.fromkeys(value))
        if len(references) > 64:
            raise MaintenanceError("credential_store_unavailable")
        descriptor, name = tempfile.mkstemp(prefix=".deskpal-credential-cleanup-", dir=path.parent)
        stage = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(references, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(stage, path)
        finally:
            stage.unlink(missing_ok=True)
        return references

    @staticmethod
    def _validate_values(values: Mapping[str, Any]) -> None:
        if not isinstance(values, Mapping) or set(values) - set(FIELDS):
            raise MaintenanceError("invalid_config")
        for name, value in values.items():
            if name == "request_use_default":
                if type(value) is not bool:
                    raise MaintenanceError("invalid_config")
            elif name == "timeout_seconds":
                if isinstance(value, bool) or not isinstance(value, (float, int)):
                    raise MaintenanceError("invalid_config")
                try:
                    if not math.isfinite(value) or value <= 0:
                        raise MaintenanceError("invalid_config")
                except (OverflowError, ValueError, TypeError):
                    raise MaintenanceError("invalid_config") from None
            elif not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value):
                raise MaintenanceError("invalid_config")
        if "memory_mode" in values and values["memory_mode"] not in {"automatic", "explicit_only", "candidate_review", "paused"}:
            raise MaintenanceError("invalid_config")
        if "base_url" in values:
            try:
                validate_base_url(values["base_url"])
            except LLMError:
                raise MaintenanceError("invalid_config") from None
        if "api_key_env" in values and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", values["api_key_env"]) is None:
            raise MaintenanceError("invalid_config")
        if values.get("credential_ref") and not WindowsCredentialStore.valid_ref(values["credential_ref"]):
            raise MaintenanceError("invalid_config")

    def _validate_text(self, text: str) -> AppConfig:
        parsed = tomllib.loads(text)
        fields: dict[str, Any] = {}
        for name, (section, key, default, _) in FIELDS.items():
            table = parsed.get(section, {})
            if not isinstance(table, dict):
                raise MaintenanceError("invalid_config")
            fields[name] = table.get(key, default)
        self._validate_values(fields)
        self._directories(fields)
        descriptor, name = tempfile.mkstemp(prefix=".deskpal-config-check-", suffix=".toml", dir=self.config_path.parent)
        candidate = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
            config = load_config(candidate, environ={})
        finally:
            candidate.unlink(missing_ok=True)
        return config

    def _directories(self, fields: Mapping[str, Any]) -> tuple[Path, Path, Path]:
        paths: list[Path] = []
        for field in ("data_dir", "workspace_dir", "model_cache_dir"):
            value = fields[field]
            if not isinstance(value, str) or not value.strip():
                raise MaintenanceError("invalid_config")
            raw = Path(value).expanduser()
            raw = raw if raw.is_absolute() else self.config_path.parent / raw
            _safe(raw)
            paths.append(raw.resolve())
        data, workspace, cache = paths
        for path in (data, workspace, cache):
            _safe(path)
            if path.exists() and not path.is_dir():
                raise MaintenanceError("unsafe_path")
        if (data == workspace or data in workspace.parents or workspace in data.parents
                or cache == data or cache in data.parents or cache == workspace
                or cache in workspace.parents or workspace in cache.parents):
            raise MaintenanceError("unsafe_path")
        return data, workspace, cache

    def _environment(self) -> dict[str, Any]:
        env_file = self.config_path.parent / ".env"
        env: dict[str, Any] = {}
        if env_file.is_file():
            if env_file.stat().st_size > 1024**2:
                raise MaintenanceError("invalid_config")
            env.update({key: value for key, value in dotenv_values(env_file, interpolate=False).items()
                        if value is not None})
        env.update(os.environ)
        return env

    def inspect(self) -> dict[str, Any]:
        try:
            content, revision = self._read()
            issues: list[str] = []
            try:
                raw = tomllib.loads(content.decode("utf-8"))
            except (ValueError, UnicodeError):
                raw = {}
                issues.append("invalid_config")
            values: dict[str, Any] = {}
            llm_raw = raw.get("llm", {})
            if not isinstance(llm_raw, dict):
                llm_raw = {}
            legacy = legacy_connection(llm_raw)
            for name, (section, key, default, _) in FIELDS.items():
                if legacy:
                    default = {"base_url": "https://api.openai.com/v1", "model": "",
                               "api_key_env": "OPENAI_API_KEY"}.get(name, default)
                if name == "credential_mode" and legacy and "provider" in llm_raw:
                    default = "system_vault" if llm_raw.get("credential_ref") else "environment"
                table = raw.get(section, {})
                value = table.get(key, default) if isinstance(table, dict) else default
                try:
                    self._validate_values({name: value})
                    values[name] = value
                except (MaintenanceError, ValueError):
                    values[name] = default
                    if "invalid_config" not in issues:
                        issues.append("invalid_config")
            # Read environment files only for presence/source; never return their values.
            env = self._environment()
            selected_env_name = env.get("DESKPAL_LLM_API_KEY_ENV", values["api_key_env"])
            if "credential_mode" not in llm_raw and (legacy or not values["credential_ref"]):
                if isinstance(selected_env_name, str) and str(env.get(selected_env_name, "") or "").strip():
                    values["credential_mode"] = "environment"
            sources = {name: "environment" if env_key in os.environ else "dotenv" if env_key in env
                       else "file" if revision != "missing" else "default"
                       for name, (_, _, _, env_key) in FIELDS.items()}
            if any(source in {"environment", "dotenv"} for source in sources.values()):
                issues.append("environment_override")
            env_name = env.get("DESKPAL_LLM_API_KEY_ENV", values["api_key_env"])
            mode = env.get("DESKPAL_LLM_CREDENTIAL_MODE", values["credential_mode"])
            present = mode == "environment" and bool(isinstance(env_name, str) and str(env.get(env_name, "") or "").strip())
            credential_source = "environment" if present else "missing"
            reference = env.get("DESKPAL_LLM_CREDENTIAL_REF", values["credential_ref"])
            if mode == "none":
                credential_source = "none"
            if mode == "system_vault" and reference and WindowsCredentialStore.valid_ref(reference) and WindowsCredentialStore.available():
                try:
                    present = bool(WindowsCredentialStore().read(reference))
                    if present:
                        credential_source = "system_vault"
                except CredentialStoreError:
                    issues.append("credential_store_unavailable")
            if revision == "missing":
                issues.append("config_missing")
            config_valid = False
            if revision != "missing" and "invalid_config" not in issues:
                try:
                    load_config(self.config_path, environ={})
                    self._directories(values)
                    config_valid = True
                except Exception:
                    issues.append("invalid_config")
            if values["provider"] != "offline" and mode != "none" and not present:
                issues.append("credential_missing")
            cleanup_refs = [reference for reference in self._cleanup_references()
                            if reference != values["credential_ref"]]
            return {"values": values, "revision": revision, "config_exists": revision != "missing",
                    "config_valid": config_valid, "credential_present": present, "credential_source": credential_source,
                    "credential_cleanup_pending": bool(cleanup_refs), "credential_cleanup_refs": cleanup_refs,
                    "sources": sources, "issues": [{"code": code, "message": message_for(code)} for code in issues]}
        except MaintenanceError:
            raise
        except Exception:
            raise MaintenanceError("io_error") from None

    def save(self, values: Mapping[str, Any], *, expected_revision: str | None,
             credential_secret: str | None = None, credential_action: str = "keep") -> dict[str, Any]:
        return self._save(values, expected_revision=expected_revision, repair=False,
                          credential_secret=credential_secret, credential_action=credential_action)

    def workspace_status(self, active: Path) -> dict[str, Any]:
        content, revision = self._read()
        try:
            section, key, default, env_key = FIELDS["workspace_dir"]
            values = tomllib.loads(content.decode("utf-8")).get(section, {})
            if not isinstance(values, dict):
                raise MaintenanceError("invalid_config")
            env = self._environment()
            value = env.get(env_key, values.get(key, default))
            if not isinstance(value, str) or not value.strip():
                raise MaintenanceError("invalid_config")
            self._validate_values({"workspace_dir": value})
            path = Path(value).expanduser()
            configured = (path if path.is_absolute() else self.config_path.parent / path).resolve()
        except (UnicodeError, ValueError):
            raise MaintenanceError("invalid_config") from None
        return {"active_path": str(active), "configured_path": str(configured), "revision": revision,
                "restart_required": configured != active, "environment_override": env_key in env}

    def save_workspace(self, path: str, *, expected_revision: str, active: Path) -> dict[str, Any]:
        values = {"workspace_dir": path}
        self._validate_values(values)
        if not Path(path).is_absolute() or not Path(path).is_dir():
            raise MaintenanceError("unsafe_path")
        self._save(values, expected_revision=expected_revision, repair=False, credential_secret=None,
                   credential_action="keep", deferred_workspace=True)
        return self.workspace_status(active)

    def repair(self, values: Mapping[str, Any], *, expected_revision: str | None,
               confirm: bool, credential_secret: str | None = None, credential_action: str = "keep") -> dict[str, Any]:
        if confirm is not True:
            raise MaintenanceError("confirmation_required")
        return self._save(values, expected_revision=expected_revision, repair=True,
                          credential_secret=credential_secret, credential_action=credential_action)

    def _save(self, values: Mapping[str, Any], *, expected_revision: str | None,
              repair: bool, credential_secret: str | None, credential_action: str,
              deferred_workspace: bool = False) -> dict[str, Any]:
        new_ref = None
        stage: Path | None = None
        published = False
        vault_attempted = False
        old_ref = ""
        cleanup_failed = False
        pending_references: list[str] = []
        try:
            self._validate_values(values)
            if credential_action not in {"keep", "replace", "remove"}:
                raise MaintenanceError("invalid_config")
            if credential_secret is not None:
                if credential_action == "remove":
                    raise MaintenanceError("invalid_config")
                credential_action = "replace"  # backward-compatible explicit secret input
            if credential_action == "replace" and credential_secret is None:
                raise MaintenanceError("credential_missing")
            if expected_revision is None:
                raise MaintenanceError("revision_conflict")
            if credential_secret is not None:
                WindowsCredentialStore.validate_secret(credential_secret)
                if not WindowsCredentialStore.available():
                    raise MaintenanceError("credential_store_unavailable")
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            with CacheLease(self.config_path.parent / ("." + self.config_path.name + ".setup"), exclusive=True):
                original, revision = self._read()
                if revision != expected_revision:
                    raise MaintenanceError("revision_conflict")
                try:
                    old_text = original.decode("utf-8")
                    old_raw = tomllib.loads(old_text)
                    old_readable = revision != "missing"
                except (UnicodeError, ValueError):
                    if not repair:
                        raise MaintenanceError("invalid_config") from None
                    old_text = ""
                    old_raw = {}
                    old_readable = False
                edited = dict(values)
                if not deferred_workspace and revision == "missing" and edited.get("provider", "deepseek") != "offline":
                    edited.setdefault("provider", "deepseek")
                    edited.setdefault("credential_mode", "system_vault")
                old_llm = old_raw.get("llm", {})
                if not isinstance(old_llm, dict):
                    old_llm = {}
                old_ref = str(old_llm.get("credential_ref", ""))
                if not deferred_workspace:
                    pending_references = self._cleanup_references()
                if "credential_ref" in edited and edited["credential_ref"] != old_ref:
                    raise MaintenanceError("invalid_config")
                old_mode = old_llm.get("credential_mode", "system_vault" if old_ref else "environment")
                legacy = legacy_connection(old_llm)
                old_key = old_llm.get("api_key_env", "OPENAI_API_KEY" if legacy else DEEPSEEK_KEY_ENV)
                same_environment = old_mode == "environment" and edited.get("api_key_env", old_key) == old_key
                if credential_action == "keep" and (old_ref or same_environment and old_llm):
                    old_url = old_llm.get("base_url", "https://api.openai.com/v1" if legacy else DEEPSEEK_URL)
                    previous = urlsplit(str(old_url))
                    candidate_llm = {**old_llm, **edited}
                    new_default = "https://api.openai.com/v1" if legacy_connection(candidate_llm) else DEEPSEEK_URL
                    candidate = urlsplit(str(candidate_llm.get("base_url", new_default)))
                    if (previous.scheme, previous.hostname, previous.port) != (candidate.scheme, candidate.hostname, candidate.port):
                        raise MaintenanceError("credential_target_changed")
                if credential_action == "remove":
                    edited["credential_ref"] = ""
                    if edited.get("credential_mode", old_mode) == "environment":
                        raise MaintenanceError("invalid_config")
                if credential_secret is not None:
                    if edited.get("credential_mode", old_llm.get("credential_mode", "system_vault")) != "system_vault":
                        raise MaintenanceError("invalid_config")
                    new_ref = "Deskpal/LLM/" + uuid.uuid4().hex
                    edited["credential_ref"] = new_ref
                    edited["credential_mode"] = "system_vault"
                text = _patch("" if repair else old_text, edited)
                config = self._validate_text(text)
                if (config.llm.provider != "offline" and not config.llm.supported
                        and (credential_secret is not None or set(edited).intersection(deepseek_connection()))):
                    raise MaintenanceError("invalid_config")
                data_dirs = {config.storage.data_dir}
                if old_readable:
                    old_storage = old_raw.get("storage", {})
                    old_dir = old_storage.get("data_dir", "data") if isinstance(old_storage, dict) else None
                    if isinstance(old_dir, str) and old_dir.strip():
                        old_path = Path(old_dir).expanduser()
                        old_path = old_path if old_path.is_absolute() else self.config_path.parent / old_path
                        _safe(old_path)
                        data_dirs.add(old_path.resolve())
                    elif not repair:
                        raise MaintenanceError("invalid_config")
                # Environment and sibling dotenv settings have the same priority
                # for both files, because the configuration root does not move.
                environment = self._environment()
                if deferred_workspace and FIELDS["workspace_dir"][3] in environment:
                    raise MaintenanceError("environment_override")
                effective = {name: environment.get(env_key, getattr(
                    config.storage if name == "data_dir" else config.sandbox if name == "workspace_dir" else config.memory,
                    name)) for name, (_, _, _, env_key) in FIELDS.items()
                    if name in {"data_dir", "workspace_dir", "model_cache_dir"}}
                effective = {name: str(value) if isinstance(value, Path) else value for name, value in effective.items()}
                data_dirs.add(self._directories(effective)[0])
                with ExitStack() as stack:
                    # The running tools keep their original sandbox until restart.
                    # Only this single-field operation can save under the config lease alone.
                    if not deferred_workspace:
                        for directory in sorted(data_dirs, key=lambda path: os.path.normcase(str(path))):
                            stack.enter_context(InstanceLock(directory))
                    if self._read()[1] != revision:
                        raise MaintenanceError("revision_conflict")
                    if credential_action in {"replace", "remove"} and WindowsCredentialStore.valid_ref(old_ref):
                        pending_references = list(dict.fromkeys([*pending_references, old_ref]))
                        self._cleanup_references(pending_references)
                    if credential_secret is not None and new_ref is not None:
                        vault_attempted = True
                        WindowsCredentialStore().write(new_ref, credential_secret)
                    descriptor, name = tempfile.mkstemp(prefix=".deskpal-config-", dir=self.config_path.parent)
                    stage = Path(name)
                    with os.fdopen(descriptor, "wb") as stream:
                        stream.write(text.encode("utf-8"))
                        stream.flush()
                        os.fsync(stream.fileno())
                    if revision != "missing":
                        backup = self.config_path.with_name(self.config_path.name + ".recovery-" + uuid.uuid4().hex)
                        with backup.open("xb") as stream:
                            stream.write(original)
                            stream.flush()
                            os.fsync(stream.fileno())
                    if self._read()[1] != revision:
                        raise MaintenanceError("revision_conflict")
                    if revision == "missing":
                        os.link(stage, self.config_path)  # no-overwrite atomic publication
                        published = True
                        try:
                            stage.unlink()
                        except OSError:
                            pass
                    else:
                        os.replace(stage, self.config_path)
                    stage = None
                    published = True
                    if deferred_workspace:
                        return {}
                    active_ref = str(edited.get("credential_ref", old_ref))
                    remaining: list[str] = []
                    for reference in pending_references:
                        if reference == active_ref:
                            remaining.append(reference)
                            continue
                        try:
                            WindowsCredentialStore().delete(reference)
                        except CredentialStoreError:
                            remaining.append(reference)
                    try:
                        self._cleanup_references(remaining)
                    except (MaintenanceError, OSError, ValueError):
                        remaining = pending_references
                    pending_references = [reference for reference in remaining if reference != active_ref]
                    cleanup_failed = bool(pending_references)
            result = self.inspect()
            result.update(configuration_reset=repair, local_recovery_copy=revision != "missing",
                          saved=True, requires_restart=True, active_revision=None,
                          credential_cleanup_pending=cleanup_failed,
                          credential_cleanup_refs=pending_references)
            return result
        except MaintenanceError:
            raise
        except (InstanceLockError, CacheLeaseError):
            raise MaintenanceError("busy") from None
        except CredentialStoreError:
            raise MaintenanceError("credential_store_unavailable") from None
        except (ValueError, TypeError):
            raise MaintenanceError("invalid_config") from None
        except Exception:
            raise MaintenanceError("io_error") from None
        finally:
            if stage is not None:
                try:
                    stage.unlink(missing_ok=True)
                except OSError:
                    pass
            if new_ref is not None and vault_attempted and not published:
                try:
                    WindowsCredentialStore().delete(new_ref)
                except CredentialStoreError:
                    pass
