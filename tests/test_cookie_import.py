import json
import tempfile

from cortex.cookie_import import dedupe_cookies, load_cookies_json_file


def test_dedupe_cookies_last_wins():
    a = [
        {"name": "sid", "value": "1", "domain": ".x.com", "path": "/"},
        {"name": "sid", "value": "2", "domain": ".x.com", "path": "/"},
    ]
    out = dedupe_cookies(a)
    assert len(out) == 1
    assert out[0]["value"] == "2"


def test_load_cookies_json_file_filters_garbage():
    payload = [
        {"name": "a", "value": "b", "domain": ".x.com", "path": "/"},
        "skip",
        {"oops": 1},
    ]
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(payload, f)
        path = f.name
    try:
        loaded = load_cookies_json_file(path)
        assert len(loaded) == 1
        assert loaded[0]["name"] == "a"
    finally:
        import os

        os.unlink(path)
