"""User-facing error translation for LLM / network failures."""


def friendly_error_message(exc: Exception) -> str:
    """Translate common LLM / network errors into user-friendly messages."""
    msg = str(exc)
    if "not a VLM" in msg or "Vision Language Model" in msg:
        return (
            "⚠️ 当前模型不支持图片输入\n\n"
            "该模型是纯文本模型，无法处理图片。"
            "请切换到支持视觉的模型（如 GLM-4V、Qwen-VL 等），或仅发送文字消息。"
        )
    if "ConnectError" in msg or "Connection error" in msg or "All connection attempts failed" in msg:
        return (
            "⚠️ 无法连接到 AI 服务\n\n"
            "请检查：1) 网络连接是否正常  2) 代理软件是否开启  3) API 地址是否正确"
        )
    if "rate limit" in msg.lower() or "429" in msg:
        return "⚠️ 请求频率过高，请稍后再试。"
    if "401" in msg or "Unauthorized" in msg or "Invalid API Key" in msg.lower():
        return "⚠️ API Key 无效或已过期，请在设置中检查配置。"
    if "context length" in msg.lower() or "maximum context" in msg.lower() or "too long" in msg.lower():
        return (
            "⚠️ 对话内容超出模型上下文长度限制\n\n"
            "请尝试开启新对话，或切换到支持更大上下文的模型。"
        )
    if "quota" in msg.lower() or "insufficient" in msg.lower() or "402" in msg:
        if "free-models-per-day" in msg or "rate limit" in msg.lower():
            return "⚠️ 免费模型每日请求次数已达上限，请等待重置(UTC 0点)或切换到其他模型。"
        if "spend limit" in msg.lower():
            return "⚠️ API Key 消费限额已达上限，请到 OpenRouter 调整限额或充值。"
        return "⚠️ API 额度不足，请检查账户余额。"
    return f"❌ 请求失败：{msg}"


# Backward-compatible alias used by tests
_friendly_error_message = friendly_error_message
