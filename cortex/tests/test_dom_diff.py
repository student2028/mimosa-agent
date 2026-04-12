import pytest
from cortex.browser_diff import diff_snapshots

def test_identical_inputs():
    text = 'heading "Hello"\nbutton "Submit" [ref=e1]'
    result = diff_snapshots(text, text)
    assert not result["changed"]
    assert result["additions"] == 0
    assert result["removals"] == 0
    assert result["unchanged"] == 2

def test_empty_inputs():
    result = diff_snapshots("", "")
    assert not result["changed"]
    assert result["additions"] == 0
    assert result["removals"] == 0
    assert result["unchanged"] == 0

def test_single_addition():
    before = 'heading "Hello"'
    after = 'heading "Hello"\nbutton "New"'
    result = diff_snapshots(before, after)
    assert result["changed"]
    assert result["additions"] == 1
    assert result["removals"] == 0
    assert result["unchanged"] == 1
    assert '+ button "New"' in result["diff"]

def test_single_removal():
    before = 'heading "Hello"\nbutton "Gone"'
    after = 'heading "Hello"'
    result = diff_snapshots(before, after)
    assert result["changed"]
    assert result["additions"] == 0
    assert result["removals"] == 1
    assert result["unchanged"] == 1
    assert '- button "Gone"' in result["diff"]

def test_mixed_changes():
    before = "heading\nbutton 1\ntext old\nfooter"
    after = "heading\nbutton 1\ntext new\nfooter"
    result = diff_snapshots(before, after)
    assert result["changed"]
    assert result["additions"] == 1
    assert result["removals"] == 1
    assert result["unchanged"] == 3
    assert '- text old' in result["diff"]
    assert '+ text new' in result["diff"]
