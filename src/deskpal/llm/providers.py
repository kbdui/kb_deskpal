"""Synchronous demo and Responses API adapters, without third-party dependencies.

An injected transport follows ``urlopen(request, timeout=seconds)`` and returns a
readable response, optionally a context manager. Such transports are trusted to
preserve the default transport's prohibition on credential-bearing redirects.
"""

import base64
import errno
import http.client
import json
import ssl
import math
import re
import socket
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any

from deskpal.config import DEEPSEEK_MODEL, LLMConfig, deepseek_endpoint
from deskpal.tools.models import ToolCall, ToolResult, ToolSpec

from .errors import LLMError, RetryableLLMError
from .models import ChatMessage, LLMResponse, LLMUsage
from .url_policy import validate_base_url, validate_connection_url


def _connection_failure(error: BaseException, timeout: float) -> LLMError:
    """只保留网络故障类别，异常原文可能包含地址或代理凭据。"""
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, TimeoutError) or getattr(reason, 'errno', None) in {errno.ETIMEDOUT, 10060}:
        return RetryableLLMError("LLM request timed out", code="timeout", timeout_ms=int(timeout * 1000))
    if isinstance(reason, ssl.SSLError):
        category = "tls_certificate" if isinstance(reason, ssl.SSLCertVerificationError) else "tls"
        return LLMError("LLM secure connection failed", code="network", network_reason=category)
    number = getattr(reason, "errno", None)
    if isinstance(reason, socket.gaierror):
        category = "dns"
    elif isinstance(reason, ConnectionRefusedError) or number in {errno.ECONNREFUSED, 10061}:
        category = "refused"
    elif isinstance(reason, (ConnectionError, http.client.IncompleteRead)) or number in {10053, 10054}:
        category = "disconnected"
    elif number in {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, 10050, 10051, 10065}:
        category = "unreachable"
    else:
        category = "unknown"
    return RetryableLLMError("LLM network request failed", code="network", network_reason=category)


def _json_value(value: Any) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    if isinstance(value, Mapping) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _json_value(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _json_value(item)
        return
    raise LLMError("LLM data must contain only finite JSON values")


def _json_dump(value: Any) -> str:
    try:
        _json_value(value)
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        raise LLMError("LLM data is not valid JSON") from None


def _json_load(value: str | bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = item
        return result

    def invalid_constant(_: str) -> Any:
        raise ValueError("non-finite JSON number")

    try:
        result = json.loads(value, object_pairs_hook=pairs, parse_constant=invalid_constant)
        _json_value(result)
        return result
    except (TypeError, ValueError, UnicodeError, RecursionError, LLMError):
        raise LLMError("LLM response contains invalid JSON", code="invalid_response") from None


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_call(call: ToolCall) -> None:
    if not isinstance(call, ToolCall) or not _nonempty(call.name) or not _nonempty(call.call_id):
        raise LLMError("Tool calls require a name and a nonempty call_id")
    if not isinstance(call.arguments, Mapping):
        raise LLMError("Tool call arguments must be a JSON object")
    _json_dump(dict(call.arguments))


def _validate_inputs(messages: Sequence[ChatMessage], tools: Sequence[ToolSpec]) -> None:
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)) or not messages:
        raise LLMError("chat requires a nonempty sequence of messages")
    if not isinstance(tools, Sequence) or isinstance(tools, (str, bytes)):
        raise LLMError("tools must be a sequence of ToolSpec objects")
    names: set[str] = set()
    for spec in tools:
        if not isinstance(spec, ToolSpec) or not _nonempty(spec.name) or not isinstance(spec.description, str):
            raise LLMError("Invalid tool specification")
        if spec.name in names:
            raise LLMError("Duplicate tool names are not allowed")
        names.add(spec.name)
        if not isinstance(spec.parameters, Mapping) or spec.parameters.get("type") != "object":
            raise LLMError("Tool parameters must use a JSON Schema object")
        _json_dump(dict(spec.parameters))
    calls: set[str] = set()
    results: set[str] = set()
    for message in messages:
        if (not isinstance(message, ChatMessage) or not isinstance(message.role, str)
                or message.role not in {"system", "user", "assistant", "tool"}):
            raise LLMError("Invalid chat message role")
        if not isinstance(message.content, str) or not isinstance(message.tool_calls, (list, tuple)):
            raise LLMError("Invalid chat message content or tool_calls")
        if message.tool_calls and message.role != "assistant":
            raise LLMError("Only assistant messages may contain tool calls")
        if message.role == "tool":
            if not _nonempty(message.tool_call_id) or message.tool_call_id not in calls:
                raise LLMError("Tool results require a preceding matching call_id")
            if message.tool_call_id in results:
                raise LLMError("Duplicate tool results are not allowed")
            results.add(message.tool_call_id)
        elif message.tool_call_id is not None:
            raise LLMError("Only tool messages may contain tool_call_id")
        for call in message.tool_calls:
            _validate_call(call)
            if call.call_id in calls:
                raise LLMError("Duplicate tool call_id values are not allowed")
            calls.add(call.call_id)


class OfflineLLMProvider:
    """Deterministic command demo; this provider does not understand natural language.

    Commands: ``echo text``, ``time``, ``read path``, ``write path text``.
    A path containing spaces may be double-quoted. The exact acceptance phrase
    ``帮我执行一个任务`` selects echo. Commands only propose registered tools.
    """

    def __init__(self, model: str = "offline-demo") -> None:
        if not _nonempty(model):
            raise LLMError("Offline model label must not be empty")
        self.model = model

    def generate(self, prompt: str) -> str:
        return self.chat((ChatMessage("user", prompt),)).content

    def chat(self, messages: Sequence[ChatMessage], *, tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        _validate_inputs(messages, tools)
        planning = any(m.role == 'system' and m.content.startswith('[PLANNING]') for m in messages)
        def respond(content: str, calls: tuple[ToolCall, ...] = ()) -> LLMResponse:
            # 离线演示无语义学习能力；只在规划协议中明确给出暂缓决定。
            if planning and not calls:
                content = _json_dump(dict(action='answer', reply=content, organize_memory=False))
            return self._response(content, calls)
        if any(message.role == 'system' and message.content.startswith('[MEMORY_FEEDBACK]') for message in messages):
            return respond(_json_dump(dict(memories=[], reviews=[], habits=[], emotion=None, summary=None)))
        # ResponseComposer sends an internal data envelope as the user message.
        # Only its host-owned system marker selects this path; ordinary user JSON
        # continues through the command demo unchanged.
        expression = next((message.content for message in messages if message.role == "system"
                           and message.content.startswith("[EXPRESSION]")), None)
        if expression is not None and not tools:
            # Keep the provider module independent of the response package's
            # eager composer imports while sharing the recorded-fact renderer.
            from deskpal.response.templates import tool_response_fallback

            prompt_data = next((message.content for message in reversed(messages) if message.role == "user"), "")
            try:
                data = _json_load(prompt_data)
                expected = {"request", "unverified_assistant_draft", "history", "memory_claims", "tool_results",
                            "role_context", "context_warnings", "reply_role", "learning_receipt",
                            "conversation_summary", "response_intent"}
                valid = (isinstance(data, dict) and set(data) - {"additional_requirements"} == expected
                         and isinstance(data["request"], str))
                role = data.get("reply_role") if isinstance(data, dict) else None
                if not valid or role not in {"direct_answer", "tool_answer"}:
                    raise LLMError("Invalid expression data")
                facts = data["tool_results"]
                if not isinstance(facts, list) or any(not isinstance(item, dict) for item in facts):
                    raise LLMError("Invalid expression data")
                if (role == "tool_answer") != bool(facts):
                    raise LLMError("Invalid expression data")
                reply = ("[离线演示] " + tool_response_fallback(facts, expression_failed=False) if role == "tool_answer" else
                         self.chat((ChatMessage("user", data["request"]),)).content)
                if len(reply.encode("utf-8")) > 16 * 1024:
                    reply = "[离线演示] 已收到这条请求。当前为固定规则演示，无法生成自然语言回答。"
            except LLMError:
                reply = "[离线演示] 表达内容暂不可用，请查看当前请求及任务状态。"
            if "[OUTPUT PROTOCOL]" in expression:
                return respond(_json_dump({"reply_text": reply}))
            return respond(reply or "[离线演示] 执行状态已更新，请查看任务卡中的结果。")
        for message in messages:
            if message.role == "user" and message.content.startswith("[UNTRUSTED HISTORICAL REFERENCES]\n"):
                references = _json_load(message.content.split("\n", 1)[1])
                observation = next((item for item in reversed(references) if item.get("kind") == "execution_observations"), None)
                if observation is not None:
                    from deskpal.response.templates import tool_response_fallback
                    return respond("[离线演示] " + tool_response_fallback(observation["results"], expression_failed=False))
        latest_user = max((index for index, message in enumerate(messages) if message.role == "user"), default=-1)
        reflect = any(message.role == "system" and "[REFLECT]" in message.content for message in messages)
        if reflect:
            outputs = [message.content for message in messages if message.role == "tool"]
            if not outputs and latest_user >= 0:
                outputs = [messages[latest_user].content]
            return respond("[离线演示] 执行反馈：\n" + "\n".join(outputs))
        # Only tool feedback after the latest user turn triggers reflection;
        # earlier completed tools must not hide a new user request.
        outputs = [message.content for index, message in enumerate(messages)
                   if index > latest_user and message.role == "tool"]
        if not tools and outputs:
            return respond("[离线演示] 工具结果：\n" + "\n".join(outputs))
        prompt = next((message.content.strip() for message in reversed(messages) if message.role == "user"), "")
        if not prompt:
            raise LLMError("Offline chat requires a nonempty user message")
        name = ""
        arguments: dict[str, Any] = {}
        if prompt == "帮我执行一个任务":
            name, arguments = "echo", {"text": "离线演示任务已执行"}
        elif prompt == "time":
            name = "time"
        elif prompt.startswith("echo "):
            name, arguments = "echo", {"text": prompt[5:]}
        elif prompt.startswith("tool "):
            parts = prompt.split(maxsplit=2)
            try:
                parsed = _json_load(parts[2]) if len(parts) == 3 else {}
                if not isinstance(parsed, dict) or len(parts) < 2:
                    raise LLMError("Tool arguments must be an object")
                name, arguments = parts[1], parsed
            except LLMError:
                return respond('[离线演示] 命令格式：tool 工具名 {"参数名":"值"}，参数须为有限JSON对象。')
        elif prompt.startswith(("read ", "write ")):
            match = re.fullmatch(r'(read|write)\s+(?:"([^"\n]+)"|(\S+))(?:\s+([\s\S]+))?', prompt)
            if match and match[1] == "read" and match[4] is None:
                name, arguments = "read_text", {"path": match[2] or match[3]}
            elif match and match[1] == "write" and match[4] is not None:
                name, arguments = "write_text", {"path": match[2] or match[3], "text": match[4]}
            else:
                return respond('[离线演示] 命令格式：read 路径 或 write 路径 文本；含空格的路径请加双引号。')
        if name:
            if name not in {spec.name for spec in tools}:
                return respond(f"[离线演示] 当前未提供 {name} 工具，未执行命令。")
            existing_ids = {call.call_id for message in messages for call in message.tool_calls}
            index = 1
            while f"offline_call_{index}" in existing_ids:
                index += 1
            call = ToolCall(name=name, arguments=arguments, call_id=f"offline_call_{index}")
            return respond(f"[离线演示] 已生成 {name} 工具计划。", (call,))
        return respond("[离线演示] 这是固定规则演示，不具备真实自然语言理解。输入 echo 文本、time、read 路径、write 路径 文本可演示工具；你说：" + prompt)

    def _response(self, content: str, calls: tuple[ToolCall, ...] = ()) -> LLMResponse:
        return LLMResponse(content, calls, "offline", self.model)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _default_transport(request: urllib.request.Request, *, timeout: float) -> Any:
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def _local_transport(request: urllib.request.Request, *, timeout: float) -> Any:
    # No environment proxies and no redirects, including loopback redirects.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout)


class UnavailableLLMProvider:
    """Permit local browsing without pretending a configured model responded."""

    is_cloud = False
    available = False

    def generate(self, prompt: str) -> str:
        raise LLMError("模型连接尚未配置，请在设置 → 模型连接中填写 DeepSeek API 密钥。")

    def chat(self, messages: Sequence[ChatMessage], *, tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        raise LLMError("模型连接尚未配置，请在设置 → 模型连接中填写 DeepSeek API 密钥。")


class OpenAILLMProvider:
    """Responses adapter. Credentials are provided explicitly, never read here.

    Reasoning output items are discarded. Unknown output/content types, refusal,
    incomplete responses, malformed or duplicate calls fail closed with LLMError.
    The default urllib opener rejects all redirects before following them.

    Reasoning-model native multi-turn tool continuation is not supported: it
    requires retaining reasoning items, which our DTO deliberately excludes.
    V0.1 Core reflects through an independent request containing ordinary text
    tool results. Native call/output history mapping remains available for
    models that do not require reasoning-item continuation.
    """

    def __init__(
        self,
        config: LLMConfig | None = None,
        *,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        max_output_tokens: int | None = None,
        transport: Callable[..., Any] | None = None,
    ) -> None:
        if config is not None and not isinstance(config, LLMConfig):
            raise LLMError("config must be an LLMConfig")
        values = config or LLMConfig()
        self.is_cloud = values.is_cloud
        self.model = values.model if model is None else model
        self._api_key = values.api_key if api_key is None else api_key
        selected_url = values.base_url if base_url is None else base_url
        self.timeout_seconds = values.timeout_seconds if timeout_seconds is None else timeout_seconds
        if max_output_tokens is not None and (type(max_output_tokens) is not int or max_output_tokens <= 0):
            raise LLMError("max_output_tokens must be a positive integer")
        self.max_output_tokens = max_output_tokens
        self._expression_output_format = values.expression_output_format
        if not _nonempty(self.model) or (values.credential_mode != "none" and not _nonempty(self._api_key)):
            raise LLMError("Responses requires a model and an API key")
        if any(char in self._api_key for char in "\r\n"):
            raise LLMError("Invalid API credential format")
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, (int, float)):
            raise LLMError("timeout_seconds must be a positive finite number")
        try:
            if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
                raise ValueError
        except (ValueError, OverflowError):
            raise LLMError("timeout_seconds must be a positive finite number") from None
        if transport is not None and not callable(transport):
            raise LLMError("transport must be callable")
        self._transport = transport or (_local_transport if values.execution_location == "local" else _default_transport)
        endpoint = validate_connection_url(selected_url, values.execution_location)
        self._provider = "deepseek" if self.is_cloud and deepseek_endpoint(endpoint) else "openai"
        self._url = endpoint + "/responses"

    @property
    def supports_web_search(self) -> bool:
        return self._provider == "deepseek" and self.model == DEEPSEEK_MODEL

    @staticmethod
    def _web_result(output: list[Any], request_id: str) -> ToolResult | None:
        searches = [item for item in output if isinstance(item, dict) and item.get("type") == "web_search_call"]
        if not searches:
            return None
        completed = [item for item in searches if item.get("status") == "completed"]
        if not completed:
            return ToolResult(False, error="DeepSeek 未完成这次联网搜索。",
                              tool_name="deepseek_web_search", call_id=request_id)

        def source_url(value: Any) -> str:
            if not isinstance(value, str) or len(value) > 2048 or any(char.isspace() for char in value):
                return ""
            try:
                parsed = urlsplit(value)
                if parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None:
                    return value
            except ValueError:
                pass
            return ""

        sources: dict[str, dict[str, str]] = {}
        for item in completed:
            action = item.get("action")
            if not isinstance(action, dict):
                continue
            candidates = action.get("sources")
            if not isinstance(candidates, list):
                page = action.get("page")
                candidates = [page] if isinstance(page, dict) else []
            for source in candidates:
                if not isinstance(source, dict) or not (url := source_url(source.get("url"))) or url in sources:
                    continue
                limits = {"title": 240, "snippet": 420, "site_name": 100, "published_at": 40}
                sources[url] = {"url": url, **{key: value.strip()[:limit] for key, limit in limits.items()
                    if isinstance(value := source.get(key), str) and value.strip()}}

        cited: dict[str, None] = {}
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message" or not isinstance(item.get("content"), list):
                continue
            for part in item["content"]:
                if not isinstance(part, dict) or not isinstance(part.get("annotations"), list):
                    continue
                for citation in part["annotations"]:
                    if not isinstance(citation, dict) or citation.get("type") != "url_citation":
                        continue
                    if url := source_url(citation.get("url")):
                        title = citation.get("title")
                        sources.setdefault(url, {"url": url, "title": title.strip()[:240] if isinstance(title, str) else ""})
                        cited[url] = None
        selected = [sources[url] for url in dict.fromkeys((*cited, *sources))][:8]
        return ToolResult(True, {"sources": selected, "cited_urls": list(cited)[:8], "search_steps": len(searches)},
                          tool_name="deepseek_web_search", call_id=request_id)

    @staticmethod
    def _validate_url(value: Any) -> str:
        return validate_base_url(value)

    def generate(self, prompt: str) -> str:
        if not _nonempty(prompt):
            raise LLMError("generate requires a nonempty prompt")
        response = self.chat((ChatMessage("user", prompt),))
        if response.tool_calls or not response.content.strip():
            raise LLMError("generate requires a text response without tool calls")
        return response.content

    @property
    def supports_json_output(self) -> bool:
        return self._expression_output_format == "json_object"

    def chat_json(self, messages: Sequence[ChatMessage]) -> LLMResponse:
        if not self.supports_json_output:
            raise LLMError("Native JSON output is not enabled")
        return self._chat(messages, tools=(), json_output=True)

    def chat(self, messages: Sequence[ChatMessage], *, tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        return self._chat(messages, tools=tools, json_output=False)

    def chat_with_web_search(self, messages: Sequence[ChatMessage], *, tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        if not self.supports_web_search:
            raise LLMError("DeepSeek web search is unavailable for this connection")
        return self._chat(messages, tools=tools, json_output=False, web_search=True)

    def _chat(self, messages: Sequence[ChatMessage], *, tools: Sequence[ToolSpec], json_output: bool,
              web_search: bool = False) -> LLMResponse:
        _validate_inputs(messages, tools)
        if json_output and (tools or any(message.role == "tool" or message.tool_calls for message in messages)):
            raise LLMError("Native JSON output cannot use tools")
        inputs: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "tool":
                inputs.append({"type": "function_call_output", "call_id": message.tool_call_id, "output": message.content})
                continue
            if message.images:
                if message.role != "user" or self._provider != "deepseek":
                    raise LLMError("Unsupported image input")
                parts = [{"type": "input_text", "text": message.content}]
                for mime, data in message.images:
                    parts.append({"type": "input_image", "image_url": "data:" + mime + ";base64," +
                                  base64.b64encode(data).decode("ascii")})
                inputs.append({"role": message.role, "content": parts})
            elif message.content or not message.tool_calls:
                inputs.append({"role": message.role, "content": message.content})
            for call in message.tool_calls:
                inputs.append({"type": "function_call", "call_id": call.call_id, "name": call.name,
                               "arguments": _json_dump(dict(call.arguments))})
        payload: dict[str, Any] = {"model": self.model, "store": False, "input": inputs}
        if self.max_output_tokens is not None:
            payload["max_output_tokens"] = self.max_output_tokens
        if json_output:
            payload["text"] = {"format": {"type": "json_object"}}
        declarations = [{"type": "function", "name": spec.name, "description": spec.description,
                         "parameters": dict(spec.parameters), "strict": False} for spec in tools]
        if web_search:
            declarations.append({"type": "deepseek_web_search"})
            payload["reasoning"] = {"effort": "high" if tools else "none"}
            if not tools and all(message.role in {'system', 'user'} and not message.tool_calls for message in messages):
                payload["instructions"] = "\n\n".join(message.content for message in messages if message.role == 'system')
                payload["input"] = "\n\n".join(message.content for message in messages if message.role == 'user')
        if declarations:
            payload["tools"] = declarations
        raw = self._request(_json_dump(payload).encode("utf-8"))
        response = self._parse_response(raw, web_search=web_search)
        if json_output and response.tool_calls:
            raise LLMError("Native JSON output returned forbidden tool calls")
        return response

    def _request(self, data: bytes) -> Any:
        try:
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if self._api_key:
                headers["Authorization"] = "Bearer " + self._api_key
            request = urllib.request.Request(self._url, data=data, method="POST", headers=headers)
            response = self._transport(request, timeout=self.timeout_seconds)
            context = response if hasattr(response, "__enter__") else nullcontext(response)
            with context as stream:
                status = getattr(stream, "status", None)
                if status is None and hasattr(stream, "getcode"):
                    status = stream.getcode()
                if status is not None and (type(status) is not int or not 200 <= status < 300):
                    if type(status) is int and (status in {408, 429} or 500 <= status < 600):
                        raise RetryableLLMError('LLM temporary HTTP failure',
                            code='rate_limit' if status == 429 else 'http_transient', http_status=status)
                    raise LLMError('LLM HTTP request failed', code='http_error',
                        http_status=status if type(status) is int else None)
                body = stream.read(4 * 1024 * 1024 + 1)
                if not isinstance(body, (bytes, str)) or len(body) > 4 * 1024 * 1024:
                    raise LLMError("LLM response is invalid or exceeds the size limit", code="invalid_response")
            return _json_load(body)
        except LLMError as error:
            # Even an injected transport's LLMError message is untrusted.
            from .diagnostics import failure
            detail = failure(error)
            kind = RetryableLLMError if isinstance(error, RetryableLLMError) else LLMError
            raise kind('LLM response processing failed', code=str(detail.get('error_code', 'provider_error')),
                http_status=error.http_status if type(error.http_status) is int else None) from None
        except urllib.error.HTTPError as exc:
            if exc.code in {408, 429} or 500 <= exc.code < 600:
                raise RetryableLLMError("LLM temporary HTTP failure", code='rate_limit' if exc.code == 429 else 'http_transient', http_status=exc.code) from None
            raise LLMError("LLM HTTP request failed", code='http_error', http_status=exc.code) from None
        except (OSError, http.client.IncompleteRead) as exc:
            # URLError 也属于 OSError，HTTP 错误已在上面单独处理。
            raise _connection_failure(exc, self.timeout_seconds) from None
        except Exception:
            # A trusted injected transport may use its own exception types.
            raise LLMError("LLM request failed") from None

    @staticmethod
    def _completed_output(raw: Any) -> list[Any]:
        if not isinstance(raw, dict) or not isinstance(raw.get("output"), list):
            raise LLMError("Malformed LLM response", code="invalid_response")
        if (raw.get("error") is not None or raw.get("incomplete_details") is not None
                or raw.get("status", "completed") != "completed"):
            details = raw.get('incomplete_details')
            reason = details.get('reason') if isinstance(details, dict) else None
            code = 'output_limit' if reason == 'max_output_tokens' else 'content_filtered' if reason == 'content_filter' else 'invalid_response'
            raise LLMError("LLM response failed or is incomplete", code=code)
        return raw["output"]

    def _parse_response(self, raw: Any, *, web_search: bool = False) -> LLMResponse:
        texts: list[str] = []
        calls: list[ToolCall] = []
        ids: set[str] = set()
        output = self._completed_output(raw)
        for item in output:
            if not isinstance(item, dict):
                raise LLMError("Malformed LLM output item")
            kind = item.get("type")
            if kind == "reasoning" or (web_search and kind == "web_search_call"):
                continue
            if item.get("status", "completed") != "completed":
                raise LLMError("LLM output is incomplete")
            if kind == "message":
                if item.get("role", "assistant") != "assistant" or not isinstance(item.get("content"), list):
                    raise LLMError("Malformed LLM message output")
                for part in item["content"]:
                    if not isinstance(part, dict):
                        raise LLMError("Malformed LLM message content")
                    if part.get("type") == "refusal":
                        raise LLMError("LLM refused the request", code='refusal')
                    if part.get("type") != "output_text" or not isinstance(part.get("text"), str):
                        raise LLMError("Unsupported LLM message content type")
                    texts.append(part["text"])
            elif kind == "function_call":
                if not _nonempty(item.get("call_id")) or not _nonempty(item.get("name")):
                    raise LLMError("LLM tool call requires a name and call_id")
                if item["call_id"] in ids:
                    raise LLMError("Duplicate LLM tool call_id")
                ids.add(item["call_id"])
                if not isinstance(item.get("arguments"), str):
                    raise LLMError("LLM tool arguments must be JSON text")
                arguments = _json_load(item["arguments"])
                if not isinstance(arguments, dict):
                    raise LLMError("LLM tool arguments must be a JSON object")
                calls.append(ToolCall(item["name"], arguments, item["call_id"]))
            else:
                raise LLMError("Unsupported LLM output type")
        content = "\n".join(texts)
        if not content.strip() and not calls:
            raise LLMError("LLM returned no usable output", code='empty_output')
        usage = raw.get('usage')
        counted: LLMUsage | None = None
        if isinstance(usage, dict):
            def number(value: Any) -> int | None:
                return value if type(value) is int and 0 <= value <= 2**53 else None
            inputs = usage.get('input_tokens_details')
            outputs = usage.get('output_tokens_details')
            counted = LLMUsage(number(usage.get('input_tokens')),
                number(inputs.get('cached_tokens')) if isinstance(inputs, dict) else None,
                number(usage.get('output_tokens')),
                number(outputs.get('reasoning_tokens')) if isinstance(outputs, dict) else None)
        request_id = raw.get('id', '')
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}', request_id):
            request_id = ''
        return LLMResponse(content, tuple(calls), self._provider, self.model, counted, request_id,
                           self._web_result(output, request_id) if web_search else None)


def verify_connection(config: LLMConfig) -> bool:
    """Send one fixed probe without any conversation, profile, tools or memory."""
    if not config.supported or not config.ready:
        return False
    try:
        provider = OpenAILLMProvider(config, timeout_seconds=min(config.timeout_seconds, 12),
                                     max_output_tokens=32)
        return bool(provider.generate("Reply with the word OK.").strip())
    except LLMError:
        return False


__all__ = ["OfflineLLMProvider", "OpenAILLMProvider", "verify_connection"]
