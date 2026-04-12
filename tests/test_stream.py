import requests
import json
import sys
import time

url = "http://127.0.0.1:8000/v1/chat/completions"
data = {
    "model": "deepseek-coder", 
    "messages": [
        {"role": "user", "content": "Write a highly detailed explanation of HTTP status codes. Take your time and output a lot of text."}
    ],
    "cascade_id": "test_streaming"
}

print("Sending request...")
start_time = time.time()
first_token_time = None

try:
    with requests.post(url, json=data, stream=True) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if line:
                decoded = line.decode('utf-8')
                if decoded.startswith('data: '):
                    if decoded == 'data: [DONE]':
                        break
                    val = decoded[6:]
                    try:
                        json_val = json.loads(val)
                        if "choices" in json_val and len(json_val["choices"]) > 0:
                            delta = json_val["choices"][0].get("delta", {})
                            if "content" in delta:
                                if first_token_time is None:
                                    first_token_time = time.time()
                                    ttft = first_token_time - start_time
                                    print(f"\n\n[TTFT: {ttft:.3f}s] ", end="")
                                print(delta["content"], end="", flush=True)
                            elif "tool_call" in delta:
                                print(f"\n[TOOL CALL]: {delta['tool_call']}\n")
                    except Exception as e:
                        pass
    print(f"\n\n[Total Time: {time.time() - start_time:.3f}s]")
except Exception as e:
    print(f"Error: {e}")
