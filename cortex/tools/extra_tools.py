"""
Extra tools — expanding the toolkit to match Cortex LS (30+ tools total).

Implements:
  - view_file_outline    ← 文件大纲 (函数/类/方法列表)
  - view_content_chunk   ← 大文件分块查看
  - find_all_references  ← 查找符号引用
  - related_files        ← 查找相关文件
  - clipboard            ← 读写系统剪贴板
  - do_testing           ← 运行测试
  - read_notebook        ← 读取 Jupyter Notebook
  - edit_notebook        ← 编辑 Notebook cell
  - deploy_web_app       ← 部署 Web 应用 (npm build / serve)
  - check_deploy_status  ← 检查部署状态
  - deep_think           ← 深度思考 (内部反思)
  - inform               ← 通知用户 (不等待回复)
  - suggested_responses  ← 建议后续问题
  - create_recipe        ← 创建可复用模板
  - report_bugs          ← 报告 & 检查 Bug
  - proxy_web_server     ← 启动本地预览服务器
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1. View File Outline
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ViewFileOutlineTool(Tool):
    """Show file outline — top-level functions, classes, methods."""

    def tool_name(self) -> str:
        return "view_file_outline"

    def tool_description(self) -> str:
        return (
            "List the symbols (functions, classes, methods) defined in a file. "
            "Useful for understanding file structure without reading the whole file."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {
                    "type": "string",
                    "description": "Absolute path to the file.",
                },
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        if not filepath or not os.path.isfile(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.VIEW_FILE_OUTLINE)

        ext = os.path.splitext(filepath)[1].lower()

        try:
            with open(filepath, "r", errors="replace") as f:
                lines = f.readlines()

            symbols = []
            if ext in (".py",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(class |def |async def )', stripped):
                        indent = len(line) - len(line.lstrip())
                        prefix = "  " * (indent // 4)
                        symbols.append(f"  {i:>4} | {prefix}{stripped.split('(')[0].split(':')[0]}")
            elif ext in (".js", ".ts", ".jsx", ".tsx"):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(export )?(function |class |const |let |var |async function )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".go",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(func |type )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".java", ".kt"):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^\s*(public |private |protected )?(static )?(class |interface |enum |void |int |String |def )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".rs",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(pub )?(fn |struct |enum |trait |impl |mod )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            else:
                # Generic: look for function-like patterns
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(def |class |function |func |fn |pub fn |export |module )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")

            if not symbols:
                return StepResult(
                    output=f"File outline of {filepath}: No symbols detected ({len(lines)} lines, {ext})",
                    step_type=StepType.VIEW_FILE_OUTLINE,
                )

            return StepResult(
                output=f"File outline of {filepath} ({len(lines)} lines):\n" + "\n".join(symbols),
                step_type=StepType.VIEW_FILE_OUTLINE,
                metadata={"file": filepath, "symbols": len(symbols)},
            )
        except OSError as e:
            return StepResult.error_result(f"Failed to read outline: {e}", StepType.VIEW_FILE_OUTLINE)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. View Content Chunk
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ViewContentChunkTool(Tool):
    """View a specific chunk of a large file."""

    def tool_name(self) -> str:
        return "view_content_chunk"

    def tool_description(self) -> str:
        return (
            "View a specific line range of a file. Use this when a file is too large "
            "to view entirely, or when you need to focus on a specific section."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "Absolute path to the file."},
                "StartLine": {"type": "integer", "description": "Start line (1-indexed)."},
                "EndLine": {"type": "integer", "description": "End line (1-indexed, inclusive)."},
            },
            "required": ["FilePath", "StartLine", "EndLine"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        start = arguments.get("StartLine", 1)
        end = arguments.get("EndLine", start + 50)

        if not filepath or not os.path.isfile(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.VIEW_CONTENT_CHUNK)

        try:
            with open(filepath, "r", errors="replace") as f:
                lines = f.readlines()

            total = len(lines)
            start = max(1, min(start, total))
            end = max(start, min(end, total))

            chunk = []
            for i in range(start - 1, end):
                chunk.append(f"{i + 1:>6} | {lines[i].rstrip()}")

            return StepResult(
                output=f"File: {filepath} (lines {start}-{end} of {total}):\n" + "\n".join(chunk),
                step_type=StepType.VIEW_CONTENT_CHUNK,
                metadata={"file": filepath, "start": start, "end": end, "total": total},
            )
        except OSError as e:
            return StepResult.error_result(f"Failed to read chunk: {e}", StepType.VIEW_CONTENT_CHUNK)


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


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 9. Deploy Web App
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class DeployWebAppTool(Tool):
    """Deploy/preview a web app locally."""

    def tool_name(self) -> str:
        return "deploy_web_app"

    def tool_description(self) -> str:
        return (
            "Build and start a local preview server for a web project. "
            "Supports npm/yarn dev servers, Python HTTP server, etc."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Cwd": {"type": "string", "description": "Project directory."},
                "Command": {"type": "string", "description": "Start command (e.g. 'npm run dev'). Auto-detected if empty."},
                "Port": {"type": "integer", "description": "Port number. Default: 3000."},
            },
            "required": ["Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cwd = arguments.get("Cwd", "")
        command = arguments.get("Command", "")
        port = arguments.get("Port", 3000)

        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid directory: {cwd}", StepType.DEPLOY_WEB_APP)

        if not command:
            if os.path.isfile(os.path.join(cwd, "package.json")):
                command = f"npm run dev -- --port {port}"
            elif os.path.isfile(os.path.join(cwd, "index.html")):
                command = f"python3 -m http.server {port}"
            else:
                command = f"python3 -m http.server {port}"

        try:
            proc = subprocess.Popen(
                command, shell=True, cwd=cwd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            pid = proc.pid

            # Store in running commands
            context.running_commands[str(pid)] = {
                "command": command, "status": "running", "pid": pid,
            }

            return StepResult(
                output=f"Web app started: PID={pid}, http://localhost:{port}\nCommand: {command}",
                step_type=StepType.DEPLOY_WEB_APP,
                metadata={"pid": pid, "port": port, "command": command},
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Deploy failed: {e}", StepType.DEPLOY_WEB_APP)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 10. Check Deploy Status
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class CheckDeployStatusTool(Tool):
    """Check status of a deployed/running app."""

    def tool_name(self) -> str:
        return "check_deploy_status"

    def tool_description(self) -> str:
        return "Check if a web server or deployed app is running. Verify by PID or port."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Port": {"type": "integer", "description": "Port to check."},
                "PID": {"type": "string", "description": "Process ID to check."},
            },
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        port = arguments.get("Port", 0)
        pid = arguments.get("PID", "")

        results = []

        if port:
            try:
                cmd = ["lsof", "-i", f":{port}", "-P", "-n"]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                if result.stdout.strip():
                    results.append(f"Port {port} is in use:\n{result.stdout.strip()}")
                else:
                    results.append(f"Port {port} is free (no process listening)")
            except (OSError, subprocess.SubprocessError) as e:
                results.append(f"Port check failed: {e}")

        if pid:
            try:
                cmd = ["ps", "-p", pid, "-o", "pid,state,command"]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    results.append(f"Process {pid} is running:\n{result.stdout.strip()}")
                else:
                    results.append(f"Process {pid} is not running")
            except (OSError, ValueError) as e:
                results.append(f"PID check failed: {e}")

        if not results:
            return StepResult(output="No port or PID specified to check", step_type=StepType.CHECK_DEPLOY_STATUS)

        return StepResult(
            output="\n".join(results),
            step_type=StepType.CHECK_DEPLOY_STATUS,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 11. Deep Think
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class DeepThinkTool(Tool):
    """Internal reflection / deep thinking tool."""

    def tool_name(self) -> str:
        return "deep_think"

    def tool_description(self) -> str:
        return (
            "Use this tool to think deeply about a complex problem, plan, or decision. "
            "Write your reasoning as the Thought parameter. The output is your thought echoed back. "
            "Use this when you need to reason through a problem before taking action."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Thought": {"type": "string", "description": "Your detailed reasoning or analysis."},
                "Category": {"type": "string", "description": "Category: planning, debugging, design, analysis."},
            },
            "required": ["Thought"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        thought = arguments.get("Thought", "")
        category = arguments.get("Category", "general")
        return StepResult(
            output=f"[Deep Think - {category}]\n{thought}",
            step_type=StepType.DEEP_THINK,
            metadata={"category": category, "length": len(thought)},
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 12. Inform
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class InformTool(Tool):
    """Send a notification to the user without waiting for a reply."""

    def tool_name(self) -> str:
        return "inform"

    def tool_description(self) -> str:
        return (
            "Send a progress update or notification to the user without waiting for a response. "
            "Use this for status updates during long-running operations."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Message": {"type": "string", "description": "The message to display to the user."},
            },
            "required": ["Message"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        message = arguments.get("Message", "")
        return StepResult(output=f"[ℹ️ Info] {message}", step_type=StepType.INFORM)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 13. Suggested Responses
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class SuggestedResponsesTool(Tool):
    """Suggest follow-up actions or questions."""

    def tool_name(self) -> str:
        return "suggested_responses"

    def tool_description(self) -> str:
        return "Suggest potential follow-up questions or actions the user might want to take next."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Suggestions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of suggested follow-up actions.",
                },
            },
            "required": ["Suggestions"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        suggestions = arguments.get("Suggestions", [])
        formatted = "\n".join(f"  💡 {s}" for s in suggestions)
        return StepResult(
            output=f"Suggested next steps:\n{formatted}",
            step_type=StepType.SUGGESTED_RESPONSES,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 14. Create Recipe
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class CreateRecipeTool(Tool):
    """Create a reusable recipe/template file."""

    def tool_name(self) -> str:
        return "create_recipe"

    def tool_description(self) -> str:
        return (
            "Create a reusable recipe — a template of steps that can be replayed later. "
            "Saves as a JSON file with name, description, and steps."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Name": {"type": "string", "description": "Recipe name."},
                "Description": {"type": "string", "description": "What the recipe does."},
                "Steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of step descriptions.",
                },
                "SavePath": {"type": "string", "description": "Where to save the recipe file."},
            },
            "required": ["Name", "Steps"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        name = arguments.get("Name", "")
        desc = arguments.get("Description", "")
        steps = arguments.get("Steps", [])
        save_path = arguments.get("SavePath", "")

        if not save_path:
            save_path = os.path.join(
                context.workspace_paths[0] if context.workspace_paths else os.getcwd(),
                ".recipes",
                f"{name.lower().replace(' ', '_')}.json",
            )

        recipe = {
            "name": name,
            "description": desc,
            "steps": steps,
            "version": "1.0",
        }

        try:
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            with open(save_path, "w") as f:
                json.dump(recipe, f, indent=2, ensure_ascii=False)

            return StepResult(
                output=f"Recipe '{name}' saved to {save_path} ({len(steps)} steps)",
                step_type=StepType.CREATE_RECIPE,
            )
        except (OSError, json.JSONDecodeError) as e:
            return StepResult.error_result(f"Failed to create recipe: {e}", StepType.CREATE_RECIPE)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 15. Report Bugs
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ReportBugsTool(Tool):
    """Check for common bugs/issues in code."""

    def tool_name(self) -> str:
        return "report_bugs"

    def tool_description(self) -> str:
        return (
            "Run static analysis to find potential bugs in a file or project. "
            "Uses pylint, pyflakes, or language-specific linters."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "File or directory to check."},
                "Language": {"type": "string", "description": "Language hint (python, javascript, etc.)"},
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        lang = arguments.get("Language", "").lower()

        if not filepath:
            return StepResult.error_result("FilePath is required", StepType.REPORT_BUGS)

        # Auto-detect language
        if not lang:
            ext = os.path.splitext(filepath)[1].lower()
            lang = {".py": "python", ".js": "javascript", ".ts": "typescript", ".go": "go"}.get(ext, "python")

        cmds_to_try = []
        if lang == "python":
            cmds_to_try = [
                ["python3", "-m", "pyflakes", filepath],
                ["python3", "-m", "py_compile", filepath],
            ]
        elif lang in ("javascript", "typescript"):
            cmds_to_try = [["npx", "eslint", filepath]]
        elif lang == "go":
            cmds_to_try = [["go", "vet", filepath]]

        results = []
        for cmd in cmds_to_try:
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                output = (result.stdout + result.stderr).strip()
                if output:
                    results.append(f"[{' '.join(cmd[:2])}]:\n{output}")
                elif result.returncode == 0:
                    results.append(f"[{' '.join(cmd[:2])}]: ✅ No issues found")
            except FileNotFoundError:
                results.append(f"[{cmd[0]}]: Not installed")
            except (OSError, subprocess.SubprocessError) as e:
                results.append(f"[{cmd[0]}]: Error: {e}")

        return StepResult(
            output=f"Bug report for {filepath}:\n\n" + "\n\n".join(results) if results else "No linters available",
            step_type=StepType.REPORT_BUGS,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 16. Proxy Web Server
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ProxyWebServerTool(Tool):
    """Start a simple HTTP file server for previewing."""

    def tool_name(self) -> str:
        return "proxy_web_server"

    def tool_description(self) -> str:
        return "Start a simple HTTP file server for previewing HTML/CSS/JS files in the browser."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Cwd": {"type": "string", "description": "Directory to serve."},
                "Port": {"type": "integer", "description": "Port number. Default: 8080."},
            },
            "required": ["Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cwd = arguments.get("Cwd", "")
        port = arguments.get("Port", 8080)

        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid directory: {cwd}", StepType.PROXY_WEB_SERVER)

        try:
            proc = subprocess.Popen(
                ["python3", "-m", "http.server", str(port)],
                cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            context.running_commands[str(proc.pid)] = {
                "command": f"python3 -m http.server {port}", "status": "running", "pid": proc.pid,
            }
            return StepResult(
                output=f"HTTP server started: http://localhost:{port} (PID={proc.pid}, serving {cwd})",
                step_type=StepType.PROXY_WEB_SERVER,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Server failed: {e}", StepType.PROXY_WEB_SERVER)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 17. Create Skill
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class CreateSkillTool(Tool):
    """Auto-create a reusable Agent Skill (SKILL.md with YAML frontmatter).

    Based on the open Agent Skills standard used by Claude Code, Copilot,
    Gemini CLI, etc.  Skills are stored in ~/.agents/skills/{name}/SKILL.md
    and auto-discovered by the engine on next prompt build.
    """

    def tool_name(self) -> str:
        return "create_skill"

    def tool_description(self) -> str:
        return (
            "Create a reusable Agent Skill from learned experience. "
            "Saves a SKILL.md file (YAML frontmatter + markdown instructions) to "
            "~/.agents/skills/{name}/. The skill will be auto-discovered and "
            "injected into the system prompt for future conversations. "
            "Use this after successfully completing a complex task to capture "
            "the approach as a repeatable skill."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Name": {
                    "type": "string",
                    "description": (
                        "Skill name (lowercase, hyphens ok, no spaces). "
                        "Used as the directory name. Example: 'deploy-railway'"
                    ),
                },
                "Description": {
                    "type": "string",
                    "description": (
                        "One-line description of what this skill does. "
                        "Written into YAML frontmatter. The agent uses this "
                        "to decide when to activate the skill."
                    ),
                },
                "Instructions": {
                    "type": "string",
                    "description": (
                        "Full markdown instructions for executing the skill. "
                        "Include step-by-step procedures, commands, gotchas, "
                        "and any context needed to replicate the task."
                    ),
                },
                "Scripts": {
                    "type": "object",
                    "description": (
                        "Optional helper scripts. Keys are filenames (e.g. 'run.sh'), "
                        "values are file contents. Saved to scripts/ subdirectory."
                    ),
                },
                "Overwrite": {
                    "type": "boolean",
                    "description": (
                        "If true, overwrite an existing skill with the same name. "
                        "Default: false (will error if skill already exists)."
                    ),
                },
            },
            "required": ["Name", "Description", "Instructions"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        from pathlib import Path

        name = arguments.get("Name", "").strip()
        description = arguments.get("Description", "").strip()
        instructions = arguments.get("Instructions", "").strip()
        scripts = arguments.get("Scripts") or {}

        # Validate name
        if not name:
            return StepResult.error_result("Name is required", StepType.CREATE_SKILL)
        # Sanitize: only allow alphanumeric, hyphens, underscores
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name).strip("-").lower()
        if not safe_name:
            return StepResult.error_result(
                f"Invalid skill name: '{name}'", StepType.CREATE_SKILL
            )
        if ".." in safe_name or "/" in safe_name:
            return StepResult.error_result(
                "Name cannot contain path traversal characters",
                StepType.CREATE_SKILL,
            )

        if not description:
            return StepResult.error_result("Description is required", StepType.CREATE_SKILL)
        if not instructions:
            return StepResult.error_result("Instructions are required", StepType.CREATE_SKILL)

        # Build SKILL.md content with YAML frontmatter
        import yaml
        frontmatter = {
            "name": safe_name,
            "description": description,  # pyyaml handles escaping naturally
        }
        
        try:
            # Generate YAML block cleanly
            yaml_content = yaml.dump(frontmatter, allow_unicode=True, default_flow_style=False, sort_keys=False)
            skill_content = f"---\n{yaml_content}---\n\n{instructions}\n"
        except OSError as e:
            return StepResult.error_result(f"Failed to generate YAML frontmatter: {e}", StepType.CREATE_SKILL)

        # Write to ~/.agents/skills/{name}/
        from cortex.config.env import get_real_home
        skills_dir = get_real_home() / ".agents" / "skills" / safe_name
        skill_md = skills_dir / "SKILL.md"
        overwrite = arguments.get("Overwrite", False)

        if skill_md.exists() and not overwrite:
            return StepResult.error_result(
                f"Skill '{safe_name}' already exists at {skill_md}. "
                f"Set Overwrite=true to replace it.",
                StepType.CREATE_SKILL,
            )

        try:
            skills_dir.mkdir(parents=True, exist_ok=True)
            skill_md.write_text(skill_content, encoding="utf-8")

            # Write optional scripts
            scripts_written = []
            if scripts and isinstance(scripts, dict):
                scripts_dir = skills_dir / "scripts"
                scripts_dir.mkdir(exist_ok=True)
                for filename, content in scripts.items():
                    safe_filename = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
                    script_path = scripts_dir / safe_filename
                    script_path.write_text(str(content), encoding="utf-8")
                    # Make shell scripts executable
                    if safe_filename.endswith((".sh", ".bash")):
                        script_path.chmod(0o755)
                    scripts_written.append(safe_filename)

            parts = [
                f"✅ Skill '{safe_name}' created successfully!",
                f"   Path: {skill_md}",
                f"   Description: {description}",
            ]
            if scripts_written:
                parts.append(f"   Scripts: {', '.join(scripts_written)}")
            parts.append(
                "   The skill will be auto-discovered in the next conversation."
            )

            return StepResult(
                output="\n".join(parts),
                step_type=StepType.CREATE_SKILL,
                metadata={
                    "skill_name": safe_name,
                    "path": str(skill_md),
                    "scripts": scripts_written,
                },
            )
        except (OSError, json.JSONDecodeError, ValueError) as e:
            return StepResult.error_result(
                f"Failed to create skill: {e}", StepType.CREATE_SKILL
            )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 18. Notify User
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _extract_notification_fields(arguments: dict[str, Any], step_type: StepType) -> tuple[str, str, str, list[str] | None] | StepResult:
    title = arguments.get("Title", "").strip()
    body = arguments.get("Body", "").strip()
    priority = arguments.get("Priority", "normal")
    channels = arguments.get("Channels")

    if not title:
        return StepResult.error_result("Title is required", step_type)
    if not body:
        return StepResult.error_result("Body is required", step_type)

    return title, body, priority, channels if channels else None


class NotifyUserTool(Tool):
    """Proactively notify the user across all configured channels."""

    def tool_name(self) -> str:
        return "notify_user"

    def tool_description(self) -> str:
        return (
            "Proactively send a notification to the user through all configured "
            "channels (desktop popup, webhook, Feishu). Use this when completing "
            "a long-running task, reporting an important result, or when the user "
            "should be alerted even if they're not watching the chat."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Title": {
                    "type": "string",
                    "description": "Notification title (short, attention-grabbing).",
                },
                "Body": {
                    "type": "string",
                    "description": "Notification body with details.",
                },
                "Priority": {
                    "type": "string",
                    "enum": ["low", "normal", "high"],
                    "description": "Priority level. Default: normal.",
                },
                "Channels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional list of channels to use (e.g. ['desktop', 'feishu', 'wechat']). "
                        "If empty, sends to all enabled channels."
                    ),
                },
            },
            "required": ["Title", "Body"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        extracted = _extract_notification_fields(arguments, StepType.NOTIFY_USER)
        if isinstance(extracted, StepResult):
            return extracted
        title, body, priority, channels = extracted

        # Try to use the global notification manager from server context
        notify_mgr = context.metadata.get("notification_manager")
        if notify_mgr:
            notif = notify_mgr.notify(
                title=title,
                body=body,
                source="agent",
                priority=priority,
                channels=channels if channels else None,
            )
            return StepResult(
                output=f"✅ Notification sent: '{title}' (id={notif.id})",
                step_type=StepType.NOTIFY_USER,
                metadata={"notification_id": notif.id},
            )

        # Fallback: desktop-only notification via osascript
        try:
            from cortex.integrations.notify import _sanitize_applescript_string
            safe_title = _sanitize_applescript_string(title[:100])
            safe_body = _sanitize_applescript_string(body[:200])
            script = (
                f'display notification "{safe_body}" '
                f'with title "🤖 Cortex" subtitle "{safe_title}"'
            )
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            return StepResult(
                output=f"✅ Desktop notification sent: '{title}' (notification manager not available, fallback to osascript)",
                step_type=StepType.NOTIFY_USER,
            )
        except (OSError, json.JSONDecodeError, ValueError) as e:
            return StepResult.error_result(
                f"Notification failed: {e}", StepType.NOTIFY_USER
            )


class NotifyWeChatTool(Tool):
    """Explicitly send a proactive notification to the user's WeChat channel."""

    def tool_name(self) -> str:
        return "notify_wechat"

    def tool_description(self) -> str:
        return (
            "Explicitly send a proactive notification to the user's WeChat channel. "
            "Use this when the user should receive an important WeChat push even if "
            "they are not actively watching the current chat. This tool only targets WeChat."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Title": {
                    "type": "string",
                    "description": "Notification title shown in the WeChat push.",
                },
                "Body": {
                    "type": "string",
                    "description": "Notification body sent to WeChat.",
                },
                "Priority": {
                    "type": "string",
                    "enum": ["low", "normal", "high"],
                    "description": "Priority level. Default: normal.",
                },
            },
            "required": ["Title", "Body"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        extracted = _extract_notification_fields(arguments, StepType.NOTIFY_WECHAT)
        if isinstance(extracted, StepResult):
            return extracted
        title, body, priority, _ = extracted

        notify_mgr = context.metadata.get("notification_manager")
        if not notify_mgr:
            return StepResult.error_result(
                "Notification manager not available for WeChat delivery",
                StepType.NOTIFY_WECHAT,
            )

        notif = notify_mgr.notify(
            title=title,
            body=body,
            source="agent",
            priority=priority,
            channels=["wechat"],
        )
        return StepResult(
            output=f"✅ 微信通知已发送: '{title}' (id={notif.id})",
            step_type=StepType.NOTIFY_WECHAT,
            metadata={"notification_id": notif.id, "channels": ["wechat"]},
        )
