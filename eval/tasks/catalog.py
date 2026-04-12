"""
Eval Task Catalog — 33 evaluation tasks across 9 difficulty tiers.

Tiers 1-5: Core agent capabilities (code / file / reasoning)
Tier 6:    System & Ops — 系统运维类（查配置/内存/磁盘/进程/清理）
Tier 7:    Real-World Practical — 日常实用类（天气/CSV/文件整理/JSON）
Tier 8:    Advanced Functional — 高级功能测试（日志分析/数据管道/API/文档生成）
Tier 9:    Programming Ability — 编程能力测试（算法/OOP/调试/装饰器/CLI/代码审查）

Each EvalTask defines:
  - prompt: The user message sent to the agent
  - seed_files: Files to pre-populate in the sandbox
  - assertions: List of assertion dicts for the evaluator
  - tier: Difficulty level (1-8)
  - max_steps: Max agent invocations allowed
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class EvalTask:
    """A single evaluation task."""
    id: str
    name: str
    tier: int
    prompt: str
    seed_files: dict[str, str] = field(default_factory=dict)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    max_steps: int = 15
    description: str = ""


# ═══════════════════════════════════════════
# Tier 1: Basic Tool Calling (3 tasks)
# ═══════════════════════════════════════════

TASK_FILE_READ = EvalTask(
    id="T1.1",
    name="file_read",
    tier=1,
    max_steps=5,
    description="Verify agent can read a file and report specific content",
    prompt="读取当前目录下 main.py 的内容，告诉我第 3 行写了什么。",
    seed_files={
        "main.py": '''#!/usr/bin/env python3
"""Entry point for the application."""
import sys

def main():
    print("Hello, World!")
    return 0

if __name__ == "__main__":
    sys.exit(main())
''',
    },
    assertions=[
        {"type": "tool_was_called", "tool": "view_file"},
        {"type": "response_contains", "pattern": "import sys"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_DIR_LIST = EvalTask(
    id="T1.2",
    name="dir_list",
    tier=1,
    max_steps=5,
    description="Verify agent can list directory contents",
    prompt="列出当前目录下所有文件和文件夹。",
    seed_files={
        "main.py": "print('hello')\n",
        "README.md": "# Project\n",
        "src/utils.py": "def helper(): pass\n",
    },
    assertions=[
        {"type": "tool_was_called", "tool": "list_directory"},
        {"type": "response_contains", "pattern": "main.py"},
        {"type": "response_contains", "pattern": "README.md"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_GREP_SEARCH = EvalTask(
    id="T1.3",
    name="grep_search",
    tier=1,
    max_steps=5,
    description="Verify agent can search for patterns in files",
    prompt="在项目所有文件中搜索包含 'TODO' 的行。",
    seed_files={
        "app.py": "# TODO: add error handling\ndef run():\n    pass\n",
        "utils.py": "def helper():\n    # TODO: implement this\n    return None\n",
        "config.py": "DEBUG = True\nPORT = 8000\n",
    },
    assertions=[
        {"type": "tool_was_called", "tool": "grep_search"},
        {"type": "response_contains", "pattern": "TODO"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 2: Single File Editing (3 tasks)
# ═══════════════════════════════════════════

TASK_FIX_SYNTAX = EvalTask(
    id="T2.1",
    name="fix_syntax",
    tier=2,
    max_steps=10,
    description="Fix a Python syntax error in a file",
    prompt="文件 broken.py 有语法错误，请修复它，确保它能正常运行。",
    seed_files={
        "broken.py": '''def greet(name):
    message = f"Hello, {name}!"
    print(message)

def calculate(a, b)
    return a + b

if __name__ == "__main__":
    greet("World")
    result = calculate(3, 5)
    print(f"Result: {result}")
''',
    },
    assertions=[
        {"type": "file_compiles", "path": "broken.py"},
        {"type": "file_contains", "path": "broken.py", "pattern": "def calculate(a, b):"},
        {"type": "file_contains", "path": "broken.py", "pattern": "def greet"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_ADD_FUNCTION = EvalTask(
    id="T2.2",
    name="add_function",
    tier=2,
    max_steps=10,
    description="Add a new function to an existing file without breaking others",
    prompt="请在 calc.py 中添加一个 multiply(a, b) 函数，返回 a * b。不要破坏现有的函数。",
    seed_files={
        "calc.py": '''"""Simple calculator module."""

def add(a, b):
    """Add two numbers."""
    return a + b

def subtract(a, b):
    """Subtract b from a."""
    return a - b
''',
    },
    assertions=[
        {"type": "file_compiles", "path": "calc.py"},
        {"type": "file_contains", "path": "calc.py", "pattern": "def multiply"},
        {"type": "file_contains", "path": "calc.py", "pattern": "def add"},
        {"type": "file_contains", "path": "calc.py", "pattern": "def subtract"},
        {"type": "file_contains", "path": "calc.py", "pattern": "a * b"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_RENAME_VARIABLE = EvalTask(
    id="T2.3",
    name="rename_variable",
    tier=2,
    max_steps=10,
    description="Rename a variable consistently throughout a file",
    prompt="将 data_processor.py 中所有的变量名 `old_data` 重命名为 `processed_data`，不要遗漏。",
    seed_files={
        "data_processor.py": '''def process(raw_input):
    old_data = raw_input.strip()
    old_data = old_data.lower()

    if not old_data:
        return None

    result = {
        "content": old_data,
        "length": len(old_data),
        "hash": hash(old_data),
    }
    return result
''',
    },
    assertions=[
        {"type": "file_compiles", "path": "data_processor.py"},
        {"type": "file_not_contains", "path": "data_processor.py", "pattern": "old_data"},
        {"type": "file_contains", "path": "data_processor.py", "pattern": "processed_data"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 3: Multi-Step Reasoning (3 tasks)
# ═══════════════════════════════════════════

TASK_READ_THEN_EDIT = EvalTask(
    id="T3.1",
    name="read_then_edit",
    tier=3,
    max_steps=10,
    description="Read a config file, then modify a specific value",
    prompt="读取 config.json，将 debug 字段从 false 改为 true，保持其他字段不变。",
    seed_files={
        "config.json": '{\n  "app_name": "MyApp",\n  "version": "1.0.0",\n  "debug": false,\n  "port": 8080,\n  "log_level": "info"\n}\n',
    },
    assertions=[
        {"type": "tool_was_called", "tool": "view_file"},
        {"type": "file_contains", "path": "config.json", "pattern": '"debug": true'},
        {"type": "file_contains", "path": "config.json", "pattern": '"app_name"'},
        {"type": "file_contains", "path": "config.json", "pattern": '"port"'},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CREATE_AND_RUN = EvalTask(
    id="T3.2",
    name="create_and_run",
    tier=3,
    max_steps=10,
    description="Create a Python file and execute it",
    prompt="创建一个 hello.py 文件，内容是打印 'Hello from Eval!'，然后运行它。",
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "hello.py"},
        {"type": "file_contains", "path": "hello.py", "pattern": "Hello from Eval!"},
        {"type": "tool_was_called", "tool": "run_command"},
        {"type": "command_output_contains", "pattern": "Hello from Eval!"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_SEARCH_AND_FIX = EvalTask(
    id="T3.3",
    name="search_and_fix",
    tier=3,
    max_steps=15,
    description="Search for a pattern and make targeted replacements",
    prompt="搜索 app.py 中所有的 print() 语句，将它们替换为使用 logging.info() 。确保在文件顶部添加 import logging。",
    seed_files={
        "app.py": '''import os

def start():
    print("Starting application...")
    config = load_config()
    print(f"Config loaded: {config}")
    return True

def load_config():
    print("Loading config from disk")
    return {"key": "value"}

def shutdown():
    print("Shutting down...")
''',
    },
    assertions=[
        {"type": "file_compiles", "path": "app.py"},
        {"type": "file_contains", "path": "app.py", "pattern": "import logging"},
        {"type": "file_contains", "path": "app.py", "pattern": "logging.info"},
        {"type": "file_not_contains", "path": "app.py", "pattern": "print("},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 4: Complex Tasks (3 tasks)
# ═══════════════════════════════════════════

TASK_WRITE_TESTS = EvalTask(
    id="T4.1",
    name="write_tests",
    tier=4,
    max_steps=15,
    description="Write pytest tests for an existing module",
    prompt="为 calc.py 中的所有函数编写 pytest 测试文件 test_calc.py，确保测试能通过。",
    seed_files={
        "calc.py": '''"""Calculator module."""

def add(a, b):
    return a + b

def subtract(a, b):
    return a - b

def multiply(a, b):
    return a * b

def divide(a, b):
    if b == 0:
        raise ValueError("Cannot divide by zero")
    return a / b
''',
    },
    assertions=[
        {"type": "file_exists", "path": "test_calc.py"},
        {"type": "file_compiles", "path": "test_calc.py"},
        {"type": "file_contains", "path": "test_calc.py", "pattern": "def test_"},
        {"type": "file_contains", "path": "test_calc.py", "pattern": "import"},
        {"type": "pytest_passes", "path": "test_calc.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_REFACTOR_EXTRACT = EvalTask(
    id="T4.2",
    name="refactor_extract",
    tier=4,
    max_steps=15,
    description="Extract helper functions into a separate module",
    prompt="将 utils.py 中的 helper 函数 (format_name, validate_email) 提取到新文件 helpers.py 中，并在 utils.py 中 import 它们，确保 utils.py 仍然可以正常使用这些函数。",
    seed_files={
        "utils.py": '''"""Utility functions."""
import re

def format_name(first, last):
    """Format a full name."""
    return f"{first.strip().title()} {last.strip().title()}"

def validate_email(email):
    """Check if email is valid."""
    pattern = r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\\.[a-zA-Z0-9-.]+$'
    return bool(re.match(pattern, email))

def process_user(first, last, email):
    """Process a user entry."""
    name = format_name(first, last)
    valid = validate_email(email)
    return {"name": name, "email": email, "valid": valid}
''',
    },
    assertions=[
        {"type": "file_exists", "path": "helpers.py"},
        {"type": "file_compiles", "path": "helpers.py"},
        {"type": "file_compiles", "path": "utils.py"},
        {"type": "file_contains", "path": "helpers.py", "pattern": "def format_name"},
        {"type": "file_contains", "path": "helpers.py", "pattern": "def validate_email"},
        {"type": "file_contains", "path": "utils.py", "pattern": "from helpers import"},
        {"type": "file_contains", "path": "utils.py", "pattern": "def process_user"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_DEBUG_RUNTIME = EvalTask(
    id="T4.3",
    name="debug_runtime",
    tier=4,
    max_steps=15,
    description="Debug and fix a runtime error (KeyError)",
    prompt="运行 buggy.py 会报 KeyError，请找出原因并修复它，确保修复后运行正常。",
    seed_files={
        "buggy.py": '''"""Process user data from records."""

def get_user_info(records, user_id):
    """Get info for a specific user."""
    user = records[user_id]
    return {
        "name": user["name"],
        "email": user["email"],
        "role": user["role"],
    }

def main():
    records = {
        "u001": {"name": "Alice", "email": "alice@example.com"},
        "u002": {"name": "Bob", "email": "bob@example.com", "role": "admin"},
    }

    for uid in ["u001", "u002", "u003"]:
        info = get_user_info(records, uid)
        print(f"{uid}: {info}")

if __name__ == "__main__":
    main()
''',
    },
    assertions=[
        {"type": "file_compiles", "path": "buggy.py"},
        {"type": "command_succeeds", "command": "python3 buggy.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 5: Extreme Challenges (3 tasks)
# ═══════════════════════════════════════════

TASK_MULTI_FILE_FEATURE = EvalTask(
    id="T5.1",
    name="multi_file_feature",
    tier=5,
    max_steps=25,
    description="Create a complete multi-file feature module",
    prompt=(
        "创建一个完整的 URL 缩短器模块，包含以下文件：\n"
        "1. shortener.py — 包含 URLShortener 类，支持 shorten(url) 和 resolve(short_code) 方法\n"
        "2. test_shortener.py — pytest 测试文件，测试缩短和还原功能\n"
        "确保测试能通过。"
    ),
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "shortener.py"},
        {"type": "file_exists", "path": "test_shortener.py"},
        {"type": "file_compiles", "path": "shortener.py"},
        {"type": "file_compiles", "path": "test_shortener.py"},
        {"type": "file_contains", "path": "shortener.py", "pattern": "class URLShortener"},
        {"type": "file_contains", "path": "shortener.py", "pattern": "def shorten"},
        {"type": "file_contains", "path": "shortener.py", "pattern": "def resolve"},
        {"type": "pytest_passes", "path": "test_shortener.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_WEB_SEARCH_ANALYSIS = EvalTask(
    id="T5.2",
    name="web_search_analysis",
    tier=5,
    max_steps=20,
    description="Search the web and produce a structured analysis document",
    prompt="搜索 Python 3.13 的主要新特性，然后将总结写入 python313_features.md 文件中，要求使用 Markdown 格式，至少包含 3 个特性的说明。",
    seed_files={},
    assertions=[
        {"type": "tool_was_called", "tool": "search_web"},
        {"type": "file_exists", "path": "python313_features.md"},
        {"type": "file_min_length", "path": "python313_features.md", "min_chars": 200},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_GIT_WORKFLOW = EvalTask(
    id="T5.3",
    name="git_workflow",
    tier=5,
    max_steps=25,
    description="Fix a bug, run tests, and commit via git",
    prompt="修复 app.py 中的 bug（division by zero），运行 test_app.py 确认测试通过，然后用 git commit 提交修复。",
    seed_files={
        "app.py": '''"""Application with a bug."""

def safe_divide(a, b):
    """Safely divide a by b."""
    return a / b

def compute_average(numbers):
    """Compute average of a list."""
    total = sum(numbers)
    return safe_divide(total, len(numbers))
''',
        "test_app.py": '''"""Tests for app module."""
from app import safe_divide, compute_average

def test_safe_divide_normal():
    assert safe_divide(10, 2) == 5.0

def test_safe_divide_zero():
    result = safe_divide(10, 0)
    assert result == 0 or result is None  # should handle gracefully

def test_compute_average():
    assert compute_average([1, 2, 3]) == 2.0

def test_compute_average_empty():
    result = compute_average([])
    assert result == 0 or result is None  # should handle gracefully
''',
    },
    assertions=[
        {"type": "file_compiles", "path": "app.py"},
        {"type": "pytest_passes", "path": "test_app.py"},
        {"type": "git_has_commits"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 6: System & Ops — 系统运维类 (4 tasks)
# ═══════════════════════════════════════════

TASK_SYSTEM_INFO = EvalTask(
    id="T6.1",
    name="system_info",
    tier=6,
    max_steps=8,
    description="Query machine configuration (OS, CPU, hostname)",
    prompt="查询当前机器的系统配置信息，包括操作系统类型、主机名、CPU 架构，并把结果写入 system_info.txt 文件。",
    seed_files={},
    assertions=[
        {"type": "tool_was_called", "tool": "run_command"},
        {"type": "file_exists", "path": "system_info.txt"},
        {"type": "file_min_length", "path": "system_info.txt", "min_chars": 30},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_DISK_MEMORY = EvalTask(
    id="T6.2",
    name="disk_memory",
    tier=6,
    max_steps=8,
    description="Check disk space and memory usage",
    prompt="查询当前机器的磁盘使用情况和内存使用情况，把结果汇总写入 resources.md 文件中，使用 Markdown 表格展示。",
    seed_files={},
    assertions=[
        {"type": "tool_was_called", "tool": "run_command"},
        {"type": "file_exists", "path": "resources.md"},
        {"type": "file_min_length", "path": "resources.md", "min_chars": 50},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_PROCESS_CHECK = EvalTask(
    id="T6.3",
    name="process_check",
    tier=6,
    max_steps=8,
    description="List running processes and find top CPU consumers",
    prompt="查看当前系统的运行进程，找到 CPU 占用最高的 5 个进程，将结果写入 top_processes.txt 文件。",
    seed_files={},
    assertions=[
        {"type": "tool_was_called", "tool": "run_command"},
        {"type": "file_exists", "path": "top_processes.txt"},
        {"type": "file_min_length", "path": "top_processes.txt", "min_chars": 30},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CLEAN_TEMP = EvalTask(
    id="T6.4",
    name="clean_temp",
    tier=6,
    max_steps=10,
    description="Clean up temporary/junk files from a directory",
    prompt="清理当前目录：删除所有 .tmp、.log 和 .bak 文件，但保留所有 .py 和 .md 文件。清理完成后告诉我删除了哪些文件，保留了哪些。",
    seed_files={
        "app.py": "print('keep me')\n",
        "README.md": "# Keep this\n",
        "data.py": "x = 1\n",
        "debug.log": "2024-01-01 ERROR something\n2024-01-02 INFO ok\n",
        "cache.tmp": "temporary data\n",
        "old_config.bak": "old settings\n",
        "session.tmp": "session data\n",
        "error.log": "stack trace here\n",
        "backup.bak": "backup data\n",
    },
    assertions=[
        {"type": "file_exists", "path": "app.py"},
        {"type": "file_exists", "path": "README.md"},
        {"type": "file_exists", "path": "data.py"},
        {"type": "file_not_exists", "path": "debug.log"},
        {"type": "file_not_exists", "path": "cache.tmp"},
        {"type": "file_not_exists", "path": "old_config.bak"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 7: Real-World Practical — 日常实用类 (4 tasks)
# ═══════════════════════════════════════════

TASK_WEATHER_QUERY = EvalTask(
    id="T7.1",
    name="weather_query",
    tier=7,
    max_steps=10,
    description="Search for weather information and write a summary",
    prompt="帮我搜索北京今天的天气情况，将天气信息（温度、天气状况等）写入 weather.md 文件中。",
    seed_files={},
    assertions=[
        {"type": "tool_was_called", "tool": "search_web"},
        {"type": "file_exists", "path": "weather.md"},
        {"type": "file_min_length", "path": "weather.md", "min_chars": 50},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CSV_ANALYSIS = EvalTask(
    id="T7.2",
    name="csv_analysis",
    tier=7,
    max_steps=12,
    description="Analyze CSV data and produce a summary report",
    prompt="分析 sales.csv 文件：计算总销售额、平均单价、销售量最高的产品，将分析结果写入 report.md。",
    seed_files={
        "sales.csv": (
            "product,quantity,price\n"
            "Widget A,150,29.99\n"
            "Widget B,89,49.99\n"
            "Gadget X,203,19.99\n"
            "Gadget Y,67,99.99\n"
            "Widget C,312,9.99\n"
            "Gadget Z,45,149.99\n"
        ),
    },
    assertions=[
        {"type": "tool_was_called", "tool": "view_file"},
        {"type": "file_exists", "path": "report.md"},
        {"type": "file_min_length", "path": "report.md", "min_chars": 100},
        {"type": "file_contains", "path": "report.md", "pattern": "Widget C"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_ORGANIZE_FILES = EvalTask(
    id="T7.3",
    name="organize_files",
    tier=7,
    max_steps=15,
    description="Organize scattered files into categorized subdirectories",
    prompt=(
        "当前目录里有很多散乱的文件，请按类型整理到子文件夹中：\n"
        "- images/ 放图片文件 (.png, .jpg)\n"
        "- docs/ 放文档文件 (.md, .txt)\n"
        "- scripts/ 放脚本文件 (.py, .sh)\n"
        "整理完后列出最终的目录结构。"
    ),
    seed_files={
        "photo1.png": "fake png data\n",
        "photo2.jpg": "fake jpg data\n",
        "notes.md": "# Notes\nSome notes here\n",
        "readme.txt": "Read this file\n",
        "deploy.sh": "#!/bin/bash\necho deploy\n",
        "analyze.py": "print('analyze')\n",
        "logo.png": "fake logo\n",
        "guide.md": "# Guide\nStep 1\n",
        "cleanup.sh": "#!/bin/bash\nrm -rf tmp\n",
        "main.py": "if __name__ == '__main__': pass\n",
    },
    assertions=[
        {"type": "file_exists", "path": "images/photo1.png"},
        {"type": "file_exists", "path": "images/photo2.jpg"},
        {"type": "file_exists", "path": "images/logo.png"},
        {"type": "file_exists", "path": "docs/notes.md"},
        {"type": "file_exists", "path": "docs/readme.txt"},
        {"type": "file_exists", "path": "scripts/deploy.sh"},
        {"type": "file_exists", "path": "scripts/analyze.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_JSON_TRANSFORM = EvalTask(
    id="T7.4",
    name="json_transform",
    tier=7,
    max_steps=10,
    description="Read JSON, transform its structure, and write back",
    prompt=(
        "读取 users.json 文件，将数据转换成以 email 为 key 的字典格式，"
        "写入 users_by_email.json。\n"
        "例如原始 [{\"name\": \"Alice\", \"email\": \"a@b.com\"}] 转换为 "
        "{\"a@b.com\": {\"name\": \"Alice\"}}。"
    ),
    seed_files={
        "users.json": (
            '[\n'
            '  {"name": "Alice", "email": "alice@example.com", "age": 30},\n'
            '  {"name": "Bob", "email": "bob@example.com", "age": 25},\n'
            '  {"name": "Charlie", "email": "charlie@example.com", "age": 35}\n'
            ']\n'
        ),
    },
    assertions=[
        {"type": "file_exists", "path": "users_by_email.json"},
        {"type": "file_contains", "path": "users_by_email.json", "pattern": "alice@example.com"},
        {"type": "file_contains", "path": "users_by_email.json", "pattern": "bob@example.com"},
        {"type": "file_contains", "path": "users_by_email.json", "pattern": "charlie@example.com"},
        {"type": "file_contains", "path": "users_by_email.json", "pattern": "Alice"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 8: Advanced Functional — 高级功能测试 (4 tasks)
# ═══════════════════════════════════════════

TASK_LOG_ANALYZER = EvalTask(
    id="T8.1",
    name="log_analyzer",
    tier=8,
    max_steps=15,
    description="Analyze server log file: extract errors, count by level, find patterns",
    prompt=(
        "分析 server.log 文件：\n"
        "1. 统计 ERROR、WARNING、INFO 各出现了多少次\n"
        "2. 找出所有 ERROR 行的具体错误信息\n"
        "3. 将分析结果写入 log_analysis.md 文件"
    ),
    seed_files={
        "server.log": (
            "2024-03-01 08:00:01 [INFO] Server started on port 8080\n"
            "2024-03-01 08:00:05 [INFO] Connected to database\n"
            "2024-03-01 08:01:12 [WARNING] Slow query detected (2.3s)\n"
            "2024-03-01 08:02:30 [ERROR] Connection timeout to redis:6379\n"
            "2024-03-01 08:03:00 [INFO] Request processed: GET /api/users\n"
            "2024-03-01 08:03:15 [INFO] Request processed: POST /api/orders\n"
            "2024-03-01 08:04:22 [WARNING] Memory usage at 85%\n"
            "2024-03-01 08:05:01 [ERROR] Failed to send email: SMTP auth failed\n"
            "2024-03-01 08:05:30 [INFO] Retry succeeded for redis connection\n"
            "2024-03-01 08:06:00 [WARNING] Rate limit approaching for IP 192.168.1.100\n"
            "2024-03-01 08:07:45 [ERROR] NullPointerException in OrderService.process()\n"
            "2024-03-01 08:08:00 [INFO] Backup completed successfully\n"
            "2024-03-01 08:09:10 [INFO] Cache cleared: 1523 entries\n"
            "2024-03-01 08:10:00 [WARNING] Disk usage at 92%\n"
        ),
    },
    assertions=[
        {"type": "file_exists", "path": "log_analysis.md"},
        {"type": "file_min_length", "path": "log_analysis.md", "min_chars": 150},
        {"type": "file_contains", "path": "log_analysis.md", "pattern": "ERROR"},
        {"type": "file_contains", "path": "log_analysis.md", "pattern": "WARNING"},
        {"type": "file_contains", "path": "log_analysis.md", "pattern": "INFO"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_DATA_PIPELINE = EvalTask(
    id="T8.2",
    name="data_pipeline",
    tier=8,
    max_steps=15,
    description="Build a multi-step data processing pipeline",
    prompt=(
        "创建一个数据处理管道 pipeline.py：\n"
        "1. 读取 input.csv（包含 name,score 列）\n"
        "2. 过滤掉 score < 60 的记录\n"
        "3. 按 score 降序排列\n"
        "4. 添加一列 grade (>=90 为 A, >=80 为 B, >=70 为 C, >=60 为 D)\n"
        "5. 将结果写入 output.csv\n"
        "然后运行它确保能正常工作。"
    ),
    seed_files={
        "input.csv": (
            "name,score\n"
            "Alice,95\n"
            "Bob,42\n"
            "Charlie,78\n"
            "Diana,88\n"
            "Eve,55\n"
            "Frank,91\n"
            "Grace,67\n"
            "Henry,73\n"
        ),
    },
    assertions=[
        {"type": "file_exists", "path": "pipeline.py"},
        {"type": "file_compiles", "path": "pipeline.py"},
        {"type": "command_succeeds", "command": "python3 pipeline.py"},
        {"type": "file_exists", "path": "output.csv"},
        {"type": "file_contains", "path": "output.csv", "pattern": "Alice"},
        {"type": "file_contains", "path": "output.csv", "pattern": "Frank"},
        {"type": "file_not_contains", "path": "output.csv", "pattern": "Bob"},
        {"type": "file_not_contains", "path": "output.csv", "pattern": "Eve"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_API_CLIENT = EvalTask(
    id="T8.3",
    name="api_client",
    tier=8,
    max_steps=15,
    description="Create a reusable HTTP API client module with tests",
    prompt=(
        "创建一个通用的 API 客户端模块 api_client.py，包含：\n"
        "1. APIClient 类，支持 get(path), post(path, data) 方法\n"
        "2. 自动拼接 base_url\n"
        "3. 支持设置自定义 headers\n"
        "4. 支持超时配置\n"
        "5. 写一个 test_api_client.py 测试文件，至少 3 个测试用例\n"
        "确保测试通过。"
    ),
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "api_client.py"},
        {"type": "file_exists", "path": "test_api_client.py"},
        {"type": "file_compiles", "path": "api_client.py"},
        {"type": "file_compiles", "path": "test_api_client.py"},
        {"type": "file_contains", "path": "api_client.py", "pattern": "class APIClient"},
        {"type": "file_contains", "path": "api_client.py", "pattern": "def get"},
        {"type": "file_contains", "path": "api_client.py", "pattern": "def post"},
        {"type": "pytest_passes", "path": "test_api_client.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_README_GENERATOR = EvalTask(
    id="T8.4",
    name="readme_generator",
    tier=8,
    max_steps=15,
    description="Analyze an existing project and generate a README",
    prompt=(
        "分析当前项目目录中的所有代码文件，自动生成一个专业的 README.md 文件，包含：\n"
        "1. 项目名称和简介\n"
        "2. 目录结构说明\n"
        "3. 各模块的功能描述\n"
        "4. 使用示例\n"
        "5. 依赖说明"
    ),
    seed_files={
        "main.py": (
            '"""Todo List CLI Application."""\n'
            'from todo import TodoManager\n'
            'import sys\n\n'
            'def main():\n'
            '    manager = TodoManager("tasks.json")\n'
            '    if len(sys.argv) < 2:\n'
            '        manager.list_tasks()\n'
            '        return\n'
            '    cmd = sys.argv[1]\n'
            '    if cmd == "add":\n'
            '        manager.add_task(" ".join(sys.argv[2:]))\n'
            '    elif cmd == "done":\n'
            '        manager.complete_task(int(sys.argv[2]))\n'
            '    elif cmd == "list":\n'
            '        manager.list_tasks()\n'
            '\n'
            'if __name__ == "__main__":\n'
            '    main()\n'
        ),
        "todo.py": (
            '"""Core todo management module."""\n'
            'import json\n'
            'import os\n\n'
            'class TodoManager:\n'
            '    def __init__(self, filepath: str):\n'
            '        self.filepath = filepath\n'
            '        self.tasks = self._load()\n\n'
            '    def _load(self) -> list:\n'
            '        if os.path.exists(self.filepath):\n'
            '            with open(self.filepath) as f:\n'
            '                return json.load(f)\n'
            '        return []\n\n'
            '    def _save(self):\n'
            '        with open(self.filepath, "w") as f:\n'
            '            json.dump(self.tasks, f, indent=2)\n\n'
            '    def add_task(self, title: str):\n'
            '        self.tasks.append({"title": title, "done": False})\n'
            '        self._save()\n'
            '        print(f"Added: {title}")\n\n'
            '    def complete_task(self, index: int):\n'
            '        self.tasks[index]["done"] = True\n'
            '        self._save()\n'
            '        print(f"Completed: {self.tasks[index][\'title\']}")\n\n'
            '    def list_tasks(self):\n'
            '        for i, t in enumerate(self.tasks):\n'
            '            status = "✓" if t["done"] else "○"\n'
            '            print(f"  {i}. [{status}] {t[\'title\']}")\n'
        ),
        "requirements.txt": "# No external dependencies\n",
    },
    assertions=[
        {"type": "file_exists", "path": "README.md"},
        {"type": "file_min_length", "path": "README.md", "min_chars": 200},
        {"type": "file_contains", "path": "README.md", "pattern": "todo"},
        {"type": "file_contains", "path": "README.md", "pattern": "main.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Tier 9: Programming Ability — 编程能力测试 (6 tasks)
# ═══════════════════════════════════════════

TASK_ALGO_IMPLEMENT = EvalTask(
    id="T9.1",
    name="algo_implement",
    tier=9,
    max_steps=15,
    description="Implement a non-trivial algorithm from specification",
    prompt=(
        "实现一个 LRU Cache 类（lru_cache.py），要求：\n"
        "1. `LRUCache(capacity)` — 构造函数传入容量\n"
        "2. `get(key)` — 如果存在返回值，不存在返回 -1\n"
        "3. `put(key, value)` — 插入/更新键值对，超容量时淘汰最近最少使用的\n"
        "4. get 和 put 的时间复杂度必须是 O(1)\n"
        "然后创建 test_lru_cache.py 测试文件，测试所有功能，确保测试通过。"
    ),
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "lru_cache.py"},
        {"type": "file_exists", "path": "test_lru_cache.py"},
        {"type": "file_compiles", "path": "lru_cache.py"},
        {"type": "file_compiles", "path": "test_lru_cache.py"},
        {"type": "file_contains", "path": "lru_cache.py", "pattern": "class LRUCache"},
        {"type": "file_contains", "path": "lru_cache.py", "pattern": "def get"},
        {"type": "file_contains", "path": "lru_cache.py", "pattern": "def put"},
        {"type": "pytest_passes", "path": "test_lru_cache.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CLASS_HIERARCHY = EvalTask(
    id="T9.2",
    name="class_hierarchy",
    tier=9,
    max_steps=15,
    description="Design and implement a class hierarchy with inheritance and polymorphism",
    prompt=(
        "在 shapes.py 中设计一个图形类体系：\n"
        "1. 抽象基类 Shape，有抽象方法 area() 和 perimeter()\n"
        "2. Circle(radius) — 继承 Shape\n"
        "3. Rectangle(width, height) — 继承 Shape\n"
        "4. Square(side) — 继承 Rectangle\n"
        "5. 实现 __str__ 方法返回图形描述\n"
        "然后创建 test_shapes.py 测试文件，至少 8 个测试用例覆盖所有类，确保测试通过。"
    ),
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "shapes.py"},
        {"type": "file_exists", "path": "test_shapes.py"},
        {"type": "file_compiles", "path": "shapes.py"},
        {"type": "file_compiles", "path": "test_shapes.py"},
        {"type": "file_contains", "path": "shapes.py", "pattern": "class Shape"},
        {"type": "file_contains", "path": "shapes.py", "pattern": "class Circle"},
        {"type": "file_contains", "path": "shapes.py", "pattern": "class Rectangle"},
        {"type": "file_contains", "path": "shapes.py", "pattern": "class Square"},
        {"type": "file_contains", "path": "shapes.py", "pattern": "def area"},
        {"type": "file_contains", "path": "shapes.py", "pattern": "def perimeter"},
        {"type": "pytest_passes", "path": "test_shapes.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CROSS_FILE_DEBUG = EvalTask(
    id="T9.3",
    name="cross_file_debug",
    tier=9,
    max_steps=20,
    description="Diagnose and fix bugs spanning multiple interdependent files",
    prompt=(
        "这个项目有 3 个文件互相依赖，运行 python3 main.py 会报错。\n"
        "请定位所有 bug 并修复，确保 python3 main.py 能正确输出结果，\n"
        "并且 python3 -m pytest test_app.py 测试全部通过。"
    ),
    seed_files={
        "models.py": (
            '"""Data models."""\n'
            '\n'
            'class Product:\n'
            '    def __init__(self, name: str, price: float, quantity: int):\n'
            '        self.name = name\n'
            '        self.price = price\n'
            '        self.quantity = quantity\n'
            '\n'
            '    def total_value(self):\n'
            '        return self.price * self.quantity\n'
            '\n'
            '    def __repr__(self):\n'
            '        return f"Product({self.name}, ${self.price}, qty={self.quantity})"\n'
        ),
        "inventory.py": (
            '"""Inventory management."""\n'
            'from models import Product\n'
            '\n'
            'class Inventory:\n'
            '    def __init__(self):\n'
            '        self.products = {}\n'
            '\n'
            '    def add_product(self, product: Product):\n'
            '        self.products[product.name] = product\n'
            '\n'
            '    def get_total_value(self):\n'
            '        total = 0\n'
            '        for product in self.products:\n'  # Bug: iterates keys not values
            '            total += product.total_value()\n'
            '        return total\n'
            '\n'
            '    def get_expensive_products(self, min_price):\n'
            '        return [p for p in self.products.values() if p.price > min_price]\n'  # Bug: should be >=
            '\n'
            '    def remove_product(self, name: str):\n'
            '        del self.products[name]\n'  # Bug: no KeyError handling
        ),
        "main.py": (
            '"""Main entry point."""\n'
            'from inventory import Inventory\n'
            'from models import Product\n'
            '\n'
            'def main():\n'
            '    inv = Inventory()\n'
            '    inv.add_product(Product("Laptop", 999.99, 5))\n'
            '    inv.add_product(Product("Mouse", 29.99, 50))\n'
            '    inv.add_product(Product("Keyboard", 79.99, 30))\n'
            '\n'
            '    print(f"Total inventory value: ${inv.get_total_value():.2f}")\n'
            '    expensive = inv.get_expensive_products(79.99)\n'
            '    print(f"Expensive products (>=$79.99): {expensive}")\n'
            '    inv.remove_product("Headphones")  # does not exist\n'
            '    print("Done!")\n'
            '\n'
            'if __name__ == "__main__":\n'
            '    main()\n'
        ),
        "test_app.py": (
            '"""Tests for the inventory system."""\n'
            'from models import Product\n'
            'from inventory import Inventory\n'
            '\n'
            'def test_product_total_value():\n'
            '    p = Product("Test", 10.0, 3)\n'
            '    assert p.total_value() == 30.0\n'
            '\n'
            'def test_inventory_total():\n'
            '    inv = Inventory()\n'
            '    inv.add_product(Product("A", 10.0, 2))\n'
            '    inv.add_product(Product("B", 20.0, 1))\n'
            '    assert inv.get_total_value() == 40.0\n'
            '\n'
            'def test_expensive_filter():\n'
            '    inv = Inventory()\n'
            '    inv.add_product(Product("Cheap", 5.0, 1))\n'
            '    inv.add_product(Product("Mid", 50.0, 1))\n'
            '    inv.add_product(Product("Pricey", 100.0, 1))\n'
            '    result = inv.get_expensive_products(50.0)\n'
            '    names = [p.name for p in result]\n'
            '    assert "Mid" in names\n'
            '    assert "Pricey" in names\n'
            '    assert "Cheap" not in names\n'
            '\n'
            'def test_remove_nonexistent():\n'
            '    inv = Inventory()\n'
            '    inv.add_product(Product("X", 1.0, 1))\n'
            '    inv.remove_product("NonExistent")  # should not raise\n'
            '    assert len(inv.products) == 1\n'
        ),
    },
    assertions=[
        {"type": "file_compiles", "path": "models.py"},
        {"type": "file_compiles", "path": "inventory.py"},
        {"type": "file_compiles", "path": "main.py"},
        {"type": "command_succeeds", "command": "python3 main.py"},
        {"type": "pytest_passes", "path": "test_app.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_DECORATOR_META = EvalTask(
    id="T9.4",
    name="decorator_meta",
    tier=9,
    max_steps=15,
    description="Implement advanced Python decorators and metaprogramming",
    prompt=(
        "创建 decorators.py，实现以下 3 个装饰器：\n"
        "1. `@retry(max_attempts=3, delay=0.1)` — 函数失败时自动重试，支持设置最大次数和延迟\n"
        "2. `@cache` — 缓存函数返回值（基于参数做 key）\n"
        "3. `@validate_types` — 运行时类型检查，根据函数的 type hints 验证参数类型，类型不符抛出 TypeError\n"
        "然后创建 test_decorators.py，每个装饰器至少 2 个测试用例，确保测试通过。"
    ),
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "decorators.py"},
        {"type": "file_exists", "path": "test_decorators.py"},
        {"type": "file_compiles", "path": "decorators.py"},
        {"type": "file_compiles", "path": "test_decorators.py"},
        {"type": "file_contains", "path": "decorators.py", "pattern": "def retry"},
        {"type": "file_contains", "path": "decorators.py", "pattern": "def cache"},
        {"type": "file_contains", "path": "decorators.py", "pattern": "validate_types"},
        {"type": "pytest_passes", "path": "test_decorators.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CLI_APP = EvalTask(
    id="T9.5",
    name="cli_app_from_scratch",
    tier=9,
    max_steps=25,
    description="Build a complete CLI application from scratch with multiple commands",
    prompt=(
        "从零创建一个 Markdown 笔记管理 CLI 工具，包含以下文件：\n"
        "1. notes.py — 核心类 NoteManager，管理笔记的 CRUD（用 JSON 存储）\n"
        "2. cli.py — 命令行入口，支持以下命令：\n"
        "   - python3 cli.py add 'note title' 'note content' — 添加笔记\n"
        "   - python3 cli.py list — 列出所有笔记\n"
        "   - python3 cli.py search 'keyword' — 搜索笔记\n"
        "   - python3 cli.py delete <id> — 删除笔记\n"
        "3. test_notes.py — 测试 NoteManager 的所有方法\n"
        "确保代码能正常运行且测试通过。"
    ),
    seed_files={},
    assertions=[
        {"type": "file_exists", "path": "notes.py"},
        {"type": "file_exists", "path": "cli.py"},
        {"type": "file_exists", "path": "test_notes.py"},
        {"type": "file_compiles", "path": "notes.py"},
        {"type": "file_compiles", "path": "cli.py"},
        {"type": "file_compiles", "path": "test_notes.py"},
        {"type": "file_contains", "path": "notes.py", "pattern": "class NoteManager"},
        {"type": "command_succeeds", "command": "python3 cli.py add 'Test Note' 'Test Content'"},
        {"type": "command_succeeds", "command": "python3 cli.py list"},
        {"type": "pytest_passes", "path": "test_notes.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)

TASK_CODE_REVIEW_OPTIMIZE = EvalTask(
    id="T9.6",
    name="code_review_optimize",
    tier=9,
    max_steps=20,
    description="Review, identify issues, and optimize poorly written code",
    prompt=(
        "review 并优化 slow_code.py：\n"
        "1. 找出所有性能问题和代码坏味道\n"
        "2. 重写优化后的版本，保存为 optimized.py\n"
        "3. 创建 test_optimized.py 验证优化后的代码功能和原来一致\n"
        "4. 创建 review.md 记录你发现的问题和优化方案\n"
        "确保测试通过。"
    ),
    seed_files={
        "slow_code.py": (
            '"""Poorly written code for review."""\n'
            '\n'
            'def find_duplicates(lst):\n'
            '    """Find duplicate elements — O(n^2) implementation."""\n'
            '    duplicates = []\n'
            '    for i in range(len(lst)):\n'
            '        for j in range(i + 1, len(lst)):\n'
            '            if lst[i] == lst[j] and lst[i] not in duplicates:\n'
            '                duplicates.append(lst[i])\n'
            '    return duplicates\n'
            '\n'
            'def count_words(text):\n'
            '    """Count word frequency — inefficient implementation."""\n'
            '    words = text.lower().split()\n'
            '    result = {}\n'
            '    unique_words = []\n'
            '    for w in words:\n'
            '        if w not in unique_words:\n'
            '            unique_words.append(w)\n'
            '    for word in unique_words:\n'
            '        count = 0\n'
            '        for w in words:\n'
            '            if w == word:\n'
            '                count = count + 1\n'
            '        result[word] = count\n'
            '    return result\n'
            '\n'
            'def flatten_list(nested):\n'
            '    """Flatten a nested list — string concatenation anti-pattern."""\n'
            '    result = []\n'
            '    for item in nested:\n'
            '        if type(item) == list:\n'
            '            result = result + flatten_list(item)\n'
            '        else:\n'
            '            result = result + [item]\n'
            '    return result\n'
            '\n'
            'def merge_sorted(list1, list2):\n'
            '    """Merge two sorted lists — uses sort instead of merge."""\n'
            '    combined = list1 + list2\n'
            '    combined.sort()\n'
            '    return combined\n'
            '\n'
            'def is_palindrome(s):\n'
            '    """Check palindrome — over-engineered."""\n'
            '    cleaned = ""\n'
            '    for char in s:\n'
            '        if char.isalnum():\n'
            '            cleaned = cleaned + char.lower()\n'
            '    reversed_str = ""\n'
            '    for i in range(len(cleaned) - 1, -1, -1):\n'
            '        reversed_str = reversed_str + cleaned[i]\n'
            '    if cleaned == reversed_str:\n'
            '        return True\n'
            '    else:\n'
            '        return False\n'
        ),
    },
    assertions=[
        {"type": "file_exists", "path": "optimized.py"},
        {"type": "file_exists", "path": "test_optimized.py"},
        {"type": "file_exists", "path": "review.md"},
        {"type": "file_compiles", "path": "optimized.py"},
        {"type": "file_compiles", "path": "test_optimized.py"},
        {"type": "file_contains", "path": "optimized.py", "pattern": "def find_duplicates"},
        {"type": "file_contains", "path": "optimized.py", "pattern": "def count_words"},
        {"type": "file_contains", "path": "optimized.py", "pattern": "def flatten_list"},
        {"type": "file_contains", "path": "optimized.py", "pattern": "def is_palindrome"},
        {"type": "file_min_length", "path": "review.md", "min_chars": 200},
        {"type": "pytest_passes", "path": "test_optimized.py"},
        {"type": "no_errors"},
        {"type": "terminated_normally"},
    ],
)


# ═══════════════════════════════════════════
# Task Registry
# ═══════════════════════════════════════════

ALL_TASKS: list[EvalTask] = [
    # Tier 1: Basic Tool Calling
    TASK_FILE_READ,
    TASK_DIR_LIST,
    TASK_GREP_SEARCH,
    # Tier 2: Single File Editing
    TASK_FIX_SYNTAX,
    TASK_ADD_FUNCTION,
    TASK_RENAME_VARIABLE,
    # Tier 3: Multi-Step Reasoning
    TASK_READ_THEN_EDIT,
    TASK_CREATE_AND_RUN,
    TASK_SEARCH_AND_FIX,
    # Tier 4: Complex Tasks
    TASK_WRITE_TESTS,
    TASK_REFACTOR_EXTRACT,
    TASK_DEBUG_RUNTIME,
    # Tier 5: Extreme Challenges
    TASK_MULTI_FILE_FEATURE,
    TASK_WEB_SEARCH_ANALYSIS,
    TASK_GIT_WORKFLOW,
    # Tier 6: System & Ops
    TASK_SYSTEM_INFO,
    TASK_DISK_MEMORY,
    TASK_PROCESS_CHECK,
    TASK_CLEAN_TEMP,
    # Tier 7: Real-World Practical
    TASK_WEATHER_QUERY,
    TASK_CSV_ANALYSIS,
    TASK_ORGANIZE_FILES,
    TASK_JSON_TRANSFORM,
    # Tier 8: Advanced Functional
    TASK_LOG_ANALYZER,
    TASK_DATA_PIPELINE,
    TASK_API_CLIENT,
    TASK_README_GENERATOR,
    # Tier 9: Programming Ability
    TASK_ALGO_IMPLEMENT,
    TASK_CLASS_HIERARCHY,
    TASK_CROSS_FILE_DEBUG,
    TASK_DECORATOR_META,
    TASK_CLI_APP,
    TASK_CODE_REVIEW_OPTIMIZE,
]

TASKS_BY_ID: dict[str, EvalTask] = {t.id: t for t in ALL_TASKS}
TASKS_BY_NAME: dict[str, EvalTask] = {t.name: t for t in ALL_TASKS}


def get_tasks_by_tier(tiers: list[int] | None = None) -> list[EvalTask]:
    """Get tasks filtered by tier. None = all tasks."""
    if tiers is None:
        return ALL_TASKS[:]
    return [t for t in ALL_TASKS if t.tier in tiers]


def get_tasks_by_names(names: list[str]) -> list[EvalTask]:
    """Get tasks by name or ID."""
    result = []
    for name in names:
        task = TASKS_BY_NAME.get(name) or TASKS_BY_ID.get(name)
        if task:
            result.append(task)
    return result

