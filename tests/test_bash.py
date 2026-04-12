from cortex.llm.client import LLMClient
from cortex.llm.message import ChatMessage
client = LLMClient(api_key="sk-xorsaswfomtsevghdltrdcqjlrgwlindfvzwcvrhtcusxxay", api_base="https://api.siliconflow.cn/v1", default_model="deepseek-ai/DeepSeek-V3")
tools = [{"type": "function", "function": {"name": "run_command", "description": "Run bash", "parameters": {"type": "object", "properties": {"CommandLine": {"type": "string"}, "Cwd": {"type": "string"}}, "required": ["CommandLine", "Cwd"]}}}]
res = client.create_chat_completion([ChatMessage.user("ping baidu.com")], tools=tools)
print("Tool calls:", res.message.tool_calls)
