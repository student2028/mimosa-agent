"""Workspace navigation, clipboard, testing, and notebook tools."""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 3. Find All References
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class FindAllReferencesTool(Tool):
    """Find all references to a symbol in the workspace."""

    def tool_name(self) -> str:
        return "find_all_references"

    def tool_description(self) -> str:
        return (
            "Find all references to a symbol (variable, function, class) in the workspace. "
            "Returns all files and line numbers where the symbol appears."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Symbol": {"type": "string", "description": "Symbol name to search for."},
                "SearchPath": {"type": "string", "description": "Directory to search in."},
            },
            "required": ["Symbol"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        symbol = arguments.get("Symbol", "")
        search_path = arguments.get("SearchPath", "")
        if not search_path:
            search_path = context.workspace_paths[0] if context.workspace_paths else os.getcwd()

        if not symbol:
            return StepResult.error_result("Symbol is required", StepType.FIND_ALL_REFERENCES)

        try:
            cmd = [
                "grep", "-rn", "--include=*.py", "--include=*.js", "--include=*.ts",
                "--include=*.go", "--include=*.rs", "--include=*.java", "--include=*.c",
                "--include=*.cpp", "--include=*.h", "--include=*.jsx", "--include=*.tsx",
                "-w", symbol, search_path,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            output = result.stdout.strip()

            if not output:
                return StepResult(
                    output=f"No references found for '{symbol}'",
                    step_type=StepType.FIND_ALL_REFERENCES,
                )

            lines = output.split("\n")
            count = len(lines)
            if count > 30:
                output = "\n".join(lines[:30]) + f"\n... ({count - 30} more)"

            return StepResult(
                output=f"References to '{symbol}' ({count} found):\n{output}",
                step_type=StepType.FIND_ALL_REFERENCES,
                metadata={"symbol": symbol, "count": count},
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Search failed: {e}", StepType.FIND_ALL_REFERENCES)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 4. Related Files
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class RelatedFilesTool(Tool):
    """Find files related to a given file."""

    def tool_name(self) -> str:
        return "related_files"

    def tool_description(self) -> str:
        return (
            "Find files related to a given file — e.g., test files, imports, "
            "files in the same package. Useful for understanding code dependencies."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "Absolute path to the source file."},
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        if not filepath or not os.path.isfile(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.RELATED_FILES)

        basename = os.path.basename(filepath)
        name_no_ext = os.path.splitext(basename)[0]
        ext = os.path.splitext(basename)[1]
        directory = os.path.dirname(filepath)
        workspace = context.workspace_paths[0] if context.workspace_paths else os.path.dirname(filepath)

        related = []

        # 1. Same-directory files
        try:
            for f in os.listdir(directory):
                full = os.path.join(directory, f)
                if os.path.isfile(full) and f != basename:
                    related.append(f"  📄 {full} (same directory)")
        except OSError:
            pass

        # 2. Test files
        test_patterns = [f"test_{name_no_ext}", f"{name_no_ext}_test", f"{name_no_ext}.test", f"{name_no_ext}.spec"]
        for pat in test_patterns:
            try:
                cmd = ["find", workspace, "-name", f"{pat}*", "-type", "f", "-maxdepth", "5"]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                for line in result.stdout.strip().split("\n"):
                    if line.strip():
                        related.append(f"  🧪 {line.strip()} (test file)")
            except OSError:
                pass

        # 3. Import analysis (Python)
        if ext == ".py":
            try:
                with open(filepath, "r") as f:
                    content = f.read()
                imports = re.findall(r'^(?:from|import)\s+([\w.]+)', content, re.MULTILINE)
                for imp in imports[:10]:
                    related.append(f"  📦 import {imp}")
            except (OSError, ValueError):
                pass

        if not related:
            return StepResult(output=f"No related files found for {filepath}", step_type=StepType.RELATED_FILES)

        return StepResult(
            output=f"Related files for {filepath}:\n" + "\n".join(related[:30]),
            step_type=StepType.RELATED_FILES,
            metadata={"file": filepath, "count": len(related)},
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 5. Clipboard
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ClipboardTool(Tool):
    """Read or write to the system clipboard."""

    def tool_name(self) -> str:
        return "clipboard"

    def tool_description(self) -> str:
        return "Read from or write to the system clipboard. Useful for copying text to share with the user."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Action": {"type": "string", "enum": ["read", "write"], "description": "read or write."},
                "Content": {"type": "string", "description": "Text to write (only for write action)."},
            },
            "required": ["Action"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        action = arguments.get("Action", "read")

        try:
            if action == "write":
                content = arguments.get("Content", "")
                subprocess.run(["pbcopy"], input=content.encode(), check=True, timeout=5)
                return StepResult(
                    output=f"Copied {len(content)} chars to clipboard",
                    step_type=StepType.CLIPBOARD,
                )
            else:
                result = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=5)
                content = result.stdout
                if len(content) > 3000:
                    content = content[:3000] + f"\n...[{len(content)-3000} chars truncated]"
                return StepResult(
                    output=f"Clipboard content:\n{content}" if content else "Clipboard is empty",
                    step_type=StepType.CLIPBOARD,
                )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Clipboard operation failed: {e}", StepType.CLIPBOARD)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 6. Do Testing
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class DoTestingTool(Tool):
    """Run tests for a project."""

    def tool_name(self) -> str:
        return "do_testing"

    def tool_description(self) -> str:
        return (
            "Run tests for the project using the appropriate test framework "
            "(pytest, jest, go test, cargo test, etc.). Auto-detects the framework."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Cwd": {"type": "string", "description": "Project directory."},
                "TestFile": {"type": "string", "description": "Optional specific test file to run."},
                "Framework": {"type": "string", "description": "Test framework (pytest, jest, go, cargo). Auto-detected if not set."},
            },
            "required": ["Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cwd = arguments.get("Cwd", "")
        test_file = arguments.get("TestFile", "")
        framework = arguments.get("Framework", "")

        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid directory: {cwd}", StepType.DO_TESTING)

        # Auto-detect
        if not framework:
            if os.path.exists(os.path.join(cwd, "pytest.ini")) or os.path.exists(os.path.join(cwd, "pyproject.toml")):
                framework = "pytest"
            elif os.path.exists(os.path.join(cwd, "package.json")):
                framework = "jest"
            elif os.path.exists(os.path.join(cwd, "go.mod")):
                framework = "go"
            elif os.path.exists(os.path.join(cwd, "Cargo.toml")):
                framework = "cargo"
            else:
                # Default to pytest for Python projects
                framework = "pytest"

        cmds = {
            "pytest": ["python3", "-m", "pytest", "-v", "--tb=short"] + ([test_file] if test_file else []),
            "jest": ["npx", "jest", "--verbose"] + ([test_file] if test_file else []),
            "go": ["go", "test", "-v"] + ([test_file] if test_file else ["./..."]),
            "cargo": ["cargo", "test"] + (["--", test_file] if test_file else []),
        }

        cmd = cmds.get(framework)
        if not cmd:
            return StepResult.error_result(f"Unknown test framework: {framework}", StepType.DO_TESTING)

        try:
            result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=120)
            output = (result.stdout + "\n" + result.stderr).strip()
            if len(output) > 4000:
                output = output[:4000] + f"\n...[truncated]"

            return StepResult(
                output=f"Test results ({framework}):\n{output}",
                success=result.returncode == 0,
                step_type=StepType.DO_TESTING,
                metadata={"framework": framework, "exit_code": result.returncode},
            )
        except subprocess.TimeoutExpired:
            return StepResult.error_result("Tests timed out after 120s", StepType.DO_TESTING)
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Test execution failed: {e}", StepType.DO_TESTING)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 7. Read Notebook
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ReadNotebookTool(Tool):
    """Read a Jupyter Notebook file."""

    def tool_name(self) -> str:
        return "read_notebook"

    def tool_description(self) -> str:
        return "Read and display the cells of a Jupyter Notebook (.ipynb). Shows cell type, source, and outputs."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "Path to the .ipynb file."},
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        if not filepath or not os.path.isfile(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.READ_NOTEBOOK)

        try:
            with open(filepath, "r") as f:
                nb = json.load(f)

            cells = nb.get("cells", [])
            parts = [f"Notebook: {filepath} ({len(cells)} cells)"]

            for i, cell in enumerate(cells):
                cell_type = cell.get("cell_type", "unknown")
                source = "".join(cell.get("source", []))
                if len(source) > 500:
                    source = source[:500] + "..."
                parts.append(f"\n--- Cell {i+1} [{cell_type}] ---")
                parts.append(source)

                # Show outputs for code cells
                outputs = cell.get("outputs", [])
                if outputs:
                    for out in outputs[:2]:
                        text = "".join(out.get("text", out.get("data", {}).get("text/plain", [])))
                        if text:
                            parts.append(f"[Output]: {text[:200]}")

            output = "\n".join(parts)
            if len(output) > 5000:
                output = output[:5000] + "\n...[truncated]"

            return StepResult(output=output, step_type=StepType.READ_NOTEBOOK)
        except (OSError, json.JSONDecodeError, KeyError) as e:
            return StepResult.error_result(f"Failed to read notebook: {e}", StepType.READ_NOTEBOOK)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 8. Edit Notebook
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class EditNotebookTool(Tool):
    """Edit a cell in a Jupyter Notebook."""

    def tool_name(self) -> str:
        return "edit_notebook"

    def tool_description(self) -> str:
        return "Edit a specific cell in a Jupyter Notebook. Can replace cell content or add new cells."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "Path to the .ipynb file."},
                "CellIndex": {"type": "integer", "description": "Cell index (0-based). Use -1 to append."},
                "CellType": {"type": "string", "enum": ["code", "markdown"], "description": "Cell type."},
                "Source": {"type": "string", "description": "New cell content."},
            },
            "required": ["FilePath", "CellIndex", "Source"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        cell_idx = arguments.get("CellIndex", -1)
        cell_type = arguments.get("CellType", "code")
        source = arguments.get("Source", "")

        if not filepath:
            return StepResult.error_result("FilePath is required", StepType.EDIT_NOTEBOOK)

        try:
            if os.path.isfile(filepath):
                with open(filepath, "r") as f:
                    nb = json.load(f)
            else:
                nb = {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}

            new_cell = {
                "cell_type": cell_type,
                "source": source.split("\n") if source else [],
                "metadata": {},
            }
            if cell_type == "code":
                new_cell["outputs"] = []
                new_cell["execution_count"] = None

            cells = nb.get("cells", [])
            if cell_idx < 0 or cell_idx >= len(cells):
                cells.append(new_cell)
                action = "appended"
            else:
                cells[cell_idx] = new_cell
                action = f"replaced cell {cell_idx}"

            nb["cells"] = cells
            with open(filepath, "w") as f:
                json.dump(nb, f, indent=1, ensure_ascii=False)

            return StepResult(
                output=f"Notebook {action}: {filepath} (now {len(cells)} cells)",
                step_type=StepType.EDIT_NOTEBOOK,
            )
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as e:
            return StepResult.error_result(f"Failed to edit notebook: {e}", StepType.EDIT_NOTEBOOK)
