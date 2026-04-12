import pytest
from cortex.acp.event_mapper import (
    infer_tool_kind,
    format_tool_title,
    extract_tool_locations,
    extract_tool_content,
    parse_cortex_sse_delta
)

def test_infer_tool_kind():
    assert infer_tool_kind("read_file") == "read"
    assert infer_tool_kind("write_to_file") == "edit"
    assert infer_tool_kind("run_command") == "execute"
    assert infer_tool_kind("find_grep") == "search"
    assert infer_tool_kind("fetch_url") == "fetch"
    assert infer_tool_kind("random_unknown") == "other"
    assert infer_tool_kind(None) == "other"

def test_format_tool_title():
    assert format_tool_title("search", {"query": "def main"}) == "search: query: def main"
    assert format_tool_title("read") == "read"
    # Testing truncation
    long_arg = "A" * 150
    title = format_tool_title("cmd", {"arg": long_arg})
    assert len(title) < 150
    assert "..." in title

def test_extract_tool_locations():
    # Basic path extraction
    args = {"filePath": "/tmp/test.py", "startLine": 10}
    locs = extract_tool_locations(args)
    assert len(locs) == 1
    assert locs[0] == {"path": "/tmp/test.py", "line": 10}
    
    # Nested extraction (skipping 'content' key as per our fix)
    args_nested = {
        "command": "grep",
        "target_file": "/var/log/syslog",
        "content": {
            "path": "/do/not/extract/this"
        }
    }
    locs_nested = extract_tool_locations(args_nested)
    assert len(locs_nested) == 1
    assert locs_nested[0] == {"path": "/var/log/syslog"}
    
    # FILE: marker extraction requires markers at the start of a line
    text_result = "Found error somewhere\nFILE:/etc/hosts\nMEDIA:/var/www/img.png"
    locs_text = extract_tool_locations(text_result)
    assert len(locs_text) == 2
    paths = {l["path"] for l in locs_text}
    assert "/etc/hosts" in paths
    assert "/var/www/img.png" in paths

def test_extract_tool_content():
    # String fallback
    assert extract_tool_content("simple text") == "simple text"
    
    # Content blocks list
    complex_val = {
        "content": [
            {"type": "text", "text": "hello"},
            {"type": "text", "text": "world"}
        ]
    }
    assert extract_tool_content(complex_val) == "hello\nworld"
    
    # Fallback keys
    assert extract_tool_content({"message": "error out"}) == "error out"
    assert extract_tool_content({"text": "done"}) == "done"

def test_parse_cortex_sse_delta():
    # tool_call
    data = {"cascade_id": "c1", "choices": [{"delta": {"tool_call": {"name": "test"}}}]}
    etype, edata = parse_cortex_sse_delta(data)
    assert etype == "tool_call"
    assert edata == {"name": "test"}
    
    # content
    data_content = {"cascade_id": "c1", "choices": [{"delta": {"content": "text"}}]}
    etype, edata = parse_cortex_sse_delta(data_content)
    assert etype == "content"
    assert edata == "text"
    
    # replace_content
    data_replace = {"cascade_id": "c1", "choices": [{"delta": {"replace_content": "new"}}]}
    etype, edata = parse_cortex_sse_delta(data_replace)
    assert etype == "replace_content"
    assert edata == "new"
    
    # thought (mapping 'thinking' from server to 'thought')
    data_thought = {"cascade_id": "c1", "choices": [{"delta": {"thought": "hmm"}}]}
    etype, edata = parse_cortex_sse_delta(data_thought)
    assert etype == "thought"
    assert edata == "hmm"
