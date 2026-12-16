class LLMError(RuntimeError):
    """Sanitized provider failure; never expose raw request headers or API keys."""

    def __init__(self, message: str, *, code: str = "provider_error", http_status: int | None = None,
                 network_reason: str | None = None, timeout_ms: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.network_reason = network_reason
        self.timeout_ms = timeout_ms


class RetryableLLMError(LLMError):
    """可恢复的模型调用故障，重试前需确认不会重复执行操作。"""

