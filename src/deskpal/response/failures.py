"""聊天系统提示和主动行为详情共用的失败说明。只展示已知类别，不回显异常原文。"""
from typing import Any


_NETWORK = {
    "dns": "无法解析模型服务的域名，请检查连接地址和 DNS 设置。",
    "refused": "连接被拒绝，请检查模型服务和代理是否已启动，端口是否正确。",
    "unreachable": "网络不可达，请检查网络连接和代理设置。",
    "disconnected": "与模型服务的连接中途断开了。",
    "tls_certificate": "无法验证模型服务的安全证书，请检查服务地址、系统时间和证书。",
    "tls": "与模型服务建立加密连接失败，请检查 HTTPS 配置。",
}
_HTTP = {
    400: "模型服务拒绝了请求参数，请核对模型名称和接口兼容性。",
    401: "模型服务认证失败，请检查 API 密钥。",
    402: "模型服务要求付费，请检查账户余额和额度。",
    403: "模型服务拒绝访问，请检查账户和模型权限。",
    404: "找不到模型或接口，请检查连接地址和模型名称。",
    408: "模型服务处理请求超时。",
    413: "请求内容超出模型服务允许的大小，请缩短内容。",
    429: "模型服务限制了请求，请稍后重试或检查可用额度。",
}
_REASONS = {
    "planning_output_invalid": "模型返回的答复格式不正确，自动纠正后仍未通过。",
    "timeout": "等待模型服务响应超时。",
    "network": "未能连接到模型服务，请检查网络和代理设置。",
    "rate_limit": _HTTP[429],
    "http_transient": "模型服务暂时不可用。",
    "http_error": "模型服务拒绝了本次请求，请检查模型连接设置。",
    "provider_error": "调用模型服务失败，未获得可用的答复。",
    "empty_output": "模型返回了空答复。",
    "invalid_response": "模型服务返回的数据无法解析。",
    "input_limit": "本轮内容超过模型输入限制。",
    "output_limit": "模型回复达到输出上限，内容不完整。",
    "content_filtered": "模型服务过滤了本轮内容。",
    "refusal": "模型拒绝了本轮请求。",
    "tool_unknown": "本轮选择的工具不可用，请检查插件状态。",
    "tool_denied": "缺少本次操作所需的工具授权。",
    "workspace_policy": "文件路径不符合当前工作区的访问限制。",
    "round_limit": "本轮已达到规划轮数或处理时长上限，请把剩余工作拆成较小的任务。",
    "tool_limit": "计划的操作数量超过本轮工具步骤上限，请分批处理。",
    "checkpoint_group": "模型把续办登记和其他操作放在了同一步，这组操作没有执行。",
    "checkpoint_extra": "已登记下次续办，本轮额外提出的操作已停止。",
    "duplicate_operation": "模型重复提出已处理的操作，系统已阻止重复执行。",
    "unknown_outcome": "无法确认操作结果，系统已停止后续步骤，请先核对实际结果。",
    "dependencies_changed": "执行所依据的信息已经变化，请先核对执行记录。",
}
_STAGES = {
    "observe": "准备上下文", "planning": "规划和执行", "memory": "处理记忆",
    "reflection": "生成答复", "completion audit and task storage": "保存执行结果",
}
_LEGACY = {
    "LLM request timed out": "timeout", "LLM network request failed": "network",
    "LLM temporary HTTP failure": "http_transient", "LLM HTTP request failed": "http_error",
    "LLM returned no usable output": "empty_output", "LLM refused the request": "refusal",
}


def failure_reason(data: dict[str, Any], error: str | None = None) -> str:
    code = data.get("failure_code") or _LEGACY.get(error or "")
    detail = data.get("failure_detail")
    if not isinstance(detail, dict):
        detail = {}
    status = detail.get("http_status")
    if type(status) is int and 400 <= status < 600:
        return f"HTTP {status} · " + _HTTP.get(status, _REASONS["http_transient" if status >= 500 else "http_error"])
    if code == "network":
        return _NETWORK.get(detail.get("network_reason"), _REASONS["network"])
    limit = detail.get("timeout_ms")
    if code == "timeout" and type(limit) is int and limit > 0:
        return f"等待模型服务响应超时，单次网络等待上限为 {limit / 1000:g} 秒。"
    if code in _REASONS:
        return _REASONS[code]
    if not code:
        return "这条失败记录没有保存具体原因。"
    stage = _STAGES.get(detail.get("stage"), "处理请求")
    return f"{stage}时数据校验未通过。" if code == "invalid_data" else f"{stage}时发生内部错误。"
