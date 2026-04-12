"""
Unit tests for BrowserSnapshotTool parameterization:
  - format="text" vs format="aria"
  - max_chars truncation
  - max_depth passthrough
  - diff mode interaction
"""
import os, sys, asyncio, unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from cortex.tools.universal_browser_tools import BrowserSnapshotTool
from cortex.tools.base import ExecutionContext
from cortex.browser_snapshot import SnapshotResult


def _make_mock_manager(text_content="Hello World from page", snapshot_tree="- document:\n  - heading \"Title\" [ref=e1]", last_snapshot=""):
    """Create a mock BrowserManager with controllable returns."""
    mock_page = AsyncMock()
    mock_page.url = "https://test.example.com/"
    mock_page.title = AsyncMock(return_value="Test Page")

    manager = AsyncMock()
    manager.get_active_page = AsyncMock(return_value=mock_page)
    manager.get_text = AsyncMock(return_value=text_content)
    manager.get_snapshot = AsyncMock(return_value=SnapshotResult(
        tree=snapshot_tree,
        refs={},
        stats={"refs": 1, "interactive": 1},
    ))
    manager.last_snapshot = last_snapshot
    return manager


class TestSnapshotFormat(unittest.TestCase):
    """Test format='text' vs format='aria' branching."""

    def test_text_format_returns_inner_text(self):
        """format='text' should call get_text and return readable content."""
        manager = _make_mock_manager(text_content="This is readable text")
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "text"}, ctx)
            )
        self.assertIn("## Readable Text Content Focus", result.output)
        self.assertIn("This is readable text", result.output)
        manager.get_text.assert_awaited_once()
        manager.get_snapshot.assert_not_awaited()

    def test_aria_format_returns_tree(self):
        """format='aria' (default) should call get_snapshot."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "aria"}, ctx)
            )
        self.assertIn("[ref=e1]", result.output)
        manager.get_snapshot.assert_awaited_once()
        manager.get_text.assert_not_awaited()

    def test_default_format_is_aria(self):
        """No format arg should default to aria."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({}, ctx)
            )
        manager.get_snapshot.assert_awaited_once()


class TestMaxChars(unittest.TestCase):
    """Test max_chars truncation across both formats."""

    def test_text_truncation(self):
        """Text longer than max_chars should be truncated."""
        long_text = "A" * 200
        manager = _make_mock_manager(text_content=long_text)
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "text", "max_chars": 50}, ctx)
            )
        self.assertIn("[Truncated at 50 chars]", result.output)
        # The body should NOT contain all 200 A's
        self.assertNotIn("A" * 200, result.output)

    def test_aria_truncation(self):
        """ARIA tree longer than max_chars should be truncated."""
        long_tree = "- node\n" * 500
        manager = _make_mock_manager(snapshot_tree=long_tree)
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "aria", "max_chars": 100}, ctx)
            )
        self.assertIn("[Truncated at 100 chars]", result.output)

    def test_no_truncation_when_within_limit(self):
        """Short content should NOT be truncated."""
        manager = _make_mock_manager(text_content="Short")
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "text", "max_chars": 10000}, ctx)
            )
        self.assertNotIn("Truncated", result.output)
        self.assertIn("Short", result.output)


class TestMaxDepth(unittest.TestCase):
    """Test max_depth is passed through to get_snapshot."""

    def test_max_depth_passthrough(self):
        """max_depth should be forwarded to manager.get_snapshot kwargs."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"max_depth": 3}, ctx)
            )
        call_kwargs = manager.get_snapshot.call_args
        self.assertEqual(call_kwargs.kwargs.get("max_depth") or call_kwargs[1].get("max_depth"), 3)

    def test_no_max_depth_by_default(self):
        """Without max_depth, it should NOT appear in kwargs."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            asyncio.get_event_loop().run_until_complete(
                tool.async_execute({}, ctx)
            )
        call_kwargs = manager.get_snapshot.call_args
        all_kwargs = {**call_kwargs.kwargs, **(call_kwargs[1] if len(call_kwargs) > 1 else {})}
        self.assertNotIn("max_depth", all_kwargs)


class TestDiffWithTruncation(unittest.TestCase):
    """Test diff mode interacts correctly with max_chars."""

    def test_diff_truncation(self):
        """Diff output longer than max_chars should be truncated."""
        old_snapshot = "- heading \"Old\"\n" * 100
        new_tree = "- heading \"New\"\n" * 100
        manager = _make_mock_manager(snapshot_tree=new_tree, last_snapshot=old_snapshot)
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"diff": True, "max_chars": 80}, ctx)
            )
        self.assertIn("Changes since last snapshot", result.output)
        self.assertIn("[Truncated at 80 chars]", result.output)


if __name__ == "__main__":
    unittest.main()


class TestDefensiveNormalization(unittest.TestCase):
    """Test that garbage/mistyped params from weak LLMs are silently fixed."""

    def test_format_garbage_falls_back_to_aria(self):
        """Garbage format value should fall back to 'aria'."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "TREE"}, ctx)  # wrong value
            )
        # Should NOT crash, should fall back to aria
        manager.get_snapshot.assert_awaited_once()

    def test_max_chars_as_string(self):
        """max_chars='500' (string) should be coerced to int 500."""
        manager = _make_mock_manager(text_content="A" * 1000)
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "text", "max_chars": "500"}, ctx)
            )
        self.assertIn("[Truncated at 500 chars]", result.output)

    def test_max_depth_as_float(self):
        """max_depth=3.0 (float) should be coerced to int 3."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"max_depth": 3.0}, ctx)
            )
        call_kwargs = manager.get_snapshot.call_args
        all_kw = {**call_kwargs.kwargs, **(call_kwargs[1] if len(call_kwargs) > 1 else {})}
        self.assertEqual(all_kw.get("max_depth"), 3)

    def test_boolean_as_string(self):
        """compact='true' (string) should be coerced to bool True."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"compact": "true", "interactive_only": "yes"}, ctx)
            )
        call_kwargs = manager.get_snapshot.call_args
        all_kw = {**call_kwargs.kwargs, **(call_kwargs[1] if len(call_kwargs) > 1 else {})}
        self.assertTrue(all_kw.get("compact"))
        self.assertTrue(all_kw.get("interactive_only"))

    def test_completely_empty_args(self):
        """Empty args {} should work perfectly (zero-param call from dumb model)."""
        manager = _make_mock_manager()
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({}, ctx)
            )
        self.assertIn("Page: Test Page", result.output)
        manager.get_snapshot.assert_awaited_once()

    def test_max_chars_garbage_string(self):
        """max_chars='lots' (total garbage) should fall back to 10000."""
        manager = _make_mock_manager(text_content="Hello")
        with patch("cortex.tools.universal_browser_tools.BrowserManager.get_instance", return_value=manager):
            tool = BrowserSnapshotTool()
            ctx = ExecutionContext()
            result = asyncio.get_event_loop().run_until_complete(
                tool.async_execute({"format": "text", "max_chars": "lots"}, ctx)
            )
        # Should not crash, should not truncate short text
        self.assertNotIn("Truncated", result.output)
        self.assertIn("Hello", result.output)
