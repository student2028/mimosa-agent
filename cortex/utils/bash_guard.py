"""
AST-based Bash command security auditor.

Uses tree-sitter-bash to parse shell commands into an Abstract Syntax Tree,
then walks the tree to classify risk levels. This replaces naive regex/string
matching with structural analysis that understands Shell syntax.

Design philosophy:
- **Default ALLOW** — most commands run silently (the agent needs full power)
- **Precise BLOCK** — only truly destructive/irreversible ops get flagged
- **Graceful fallback** — if tree-sitter is not installed, fall back to the
  legacy shlex-based guard in this module

Inspired by Claude Code's tree-sitter shadow parsing (aoH/jvH permission gates).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# ── Try to load tree-sitter ──────────────────────────────────────────────────
try:
    import tree_sitter_bash as _tsb
    from tree_sitter import Language as _Language, Parser as _Parser

    _BASH_LANG = _Language(_tsb.language())
    _parser = _Parser(_BASH_LANG)
    _HAS_TREE_SITTER = True
    logger.debug("tree-sitter-bash loaded successfully")
except ImportError:
    _HAS_TREE_SITTER = False
    _parser = None
    logger.info("tree-sitter-bash not available, using legacy shlex guard")


# ── Verdict ──────────────────────────────────────────────────────────────────

@dataclass
class BashGuardVerdict:
    """Result of an AST security audit on a bash command."""
    allowed: bool = True
    reason: str = ""
    risky_commands: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.allowed

    def __repr__(self) -> str:
        if self.allowed:
            return "BashGuardVerdict(ALLOW)"
        return f"BashGuardVerdict(BLOCK: {self.reason}, risky={self.risky_commands})"


# ── Risk classification ──────────────────────────────────────────────────────

# Commands that are ALWAYS safe — never flag these
_SAFE_COMMANDS: set[str] = {
    # Navigation & inspection
    "ls", "ll", "la", "dir", "pwd", "cd", "pushd", "popd",
    "cat", "head", "tail", "less", "more", "wc", "file", "stat",
    "tree", "realpath", "readlink", "basename", "dirname", "which",
    "where", "type", "whence", "command",
    # Search
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "fd", "fzf",
    "find",  # find without -delete is safe (handled specially)
    "locate", "whereis",
    # Text processing
    "echo", "printf", "sed", "awk", "sort", "uniq", "cut",
    "tr", "paste", "column", "tee", "xargs", "jq", "yq",
    "diff", "colordiff", "comm", "patch",
    # Development tools
    "git", "gh", "svn", "hg",
    "python", "python3", "pip", "pip3", "uv", "pipx", "poetry",
    "conda", "mamba", "virtualenv",
    "node", "npm", "npx", "yarn", "pnpm", "bun", "deno",
    "ruby", "gem", "bundle", "rake",
    "go", "cargo", "rustc", "rustup",
    "java", "javac", "mvn", "gradle",
    "make", "cmake", "ninja",
    "gcc", "g++", "clang", "clang++",
    # Package managers
    "apt", "apt-get", "yum", "dnf", "pacman", "brew", "port",
    # Networking (read-only observation)
    "curl", "wget", "ping", "traceroute", "dig", "nslookup",
    "host", "ifconfig", "ip", "ss", "netstat",
    # System observation
    "ps", "top", "htop", "lsof", "uptime", "uname", "whoami",
    "id", "groups", "env", "printenv", "set", "date", "cal",
    "df", "du", "free", "vmstat", "iostat", "dmesg",
    # File operations (generally safe)
    "cp", "mv", "mkdir", "touch", "ln", "rsync", "scp",
    "tar", "zip", "unzip", "gzip", "gunzip", "bzip2", "xz",
    # Docker / container (observation)
    "docker", "podman", "kubectl", "helm",
    # Editors (unlikely from agent but harmless)
    "vi", "vim", "nvim", "nano", "emacs", "code",
    # Shell builtins
    "true", "false", "test", "[", "[[", "export", "unset",
    "source", ".", "alias", "unalias", "history", "jobs",
    "fg", "bg", "wait", "sleep", "time", "timeout",
    "read", "declare", "local", "readonly", "typeset",
    "shift", "return", "exit", "trap", "ulimit",
}

# Commands that are ALWAYS dangerous — block unconditionally
_ALWAYS_DANGEROUS: set[str] = {
    "mkfs", "mkfs.ext4", "mkfs.xfs", "mkfs.btrfs", "mkfs.vfat",
    "fdisk", "gdisk", "parted", "partprobe",
    "shutdown", "reboot", "poweroff", "halt", "init",
    "mkswap", "swapon", "swapoff",
    "wipefs", "shred",
}

# Commands that need workspace-scoped checking (destructive file ops)
_WORKSPACE_SCOPED: set[str] = {
    "rm",
}

# Network commands that are dangerous when piped to a shell executor
_NETWORK_FETCH_COMMANDS: set[str] = {
    "curl", "wget",
}

# Shell executors — if these appear at the end of a pipe from a network
# fetch, it's a classic remote code execution pattern
_SHELL_EXECUTORS: set[str] = {
    "bash", "sh", "zsh", "dash", "ksh", "fish",
    "python", "python3", "perl", "ruby", "node",
}


# ── Core AST analysis ────────────────────────────────────────────────────────

def _node_text(node: Any) -> str:
    """Extract text from a tree-sitter node."""
    if node.text is None:
        return ""
    raw = node.text
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw


def _get_command_name(cmd_node: Any) -> str | None:
    """Extract the command name from a 'command' AST node."""
    for child in cmd_node.children:
        if child.type == "command_name":
            return _node_text(child).strip()
    return None


def _get_command_args(cmd_node: Any) -> list[str]:
    """Extract non-flag arguments from a 'command' AST node."""
    args: list[str] = []
    past_name = False
    for child in cmd_node.children:
        if child.type == "command_name":
            past_name = True
            continue
        if not past_name:
            continue
        text = _node_text(child).strip()
        if text:
            args.append(text)
    return args


def _resolve_path(path_token: str, cwd: str) -> str:
    """Resolve a path token to an absolute path."""
    expanded = os.path.expandvars(os.path.expanduser(path_token))
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(cwd, expanded))


def _is_within_workspace(path: str, workspace_paths: list[str]) -> bool:
    """Check if a resolved path is within any allowed workspace."""
    if not workspace_paths:
        return True
    abs_path = os.path.abspath(os.path.expanduser(path))
    for ws in workspace_paths:
        abs_ws = os.path.abspath(os.path.expanduser(ws))
        try:
            if os.path.commonpath([abs_path, abs_ws]) == abs_ws:
                return True
        except ValueError:
            continue
    return False


def _check_rm_targets(
    args: list[str], cwd: str, workspace_paths: list[str]
) -> str | None:
    """
    Check if an 'rm' command targets paths outside the workspace.
    Returns a block reason, or None if allowed.
    """
    targets: list[str] = []
    after_dash_dash = False
    for arg in args:
        if arg == "--":
            after_dash_dash = True
            continue
        if not after_dash_dash and arg.startswith("-"):
            continue
        targets.append(arg)

    for target in targets:
        resolved = _resolve_path(target, cwd)
        if not _is_within_workspace(resolved, workspace_paths):
            return (
                f"⚠️ Blocked: 'rm' targets '{target}' (resolves to '{resolved}') "
                f"which is outside the workspace. Move or delete files within "
                f"the project directory instead."
            )
    return None


def _check_find_delete(
    args: list[str], cwd: str, workspace_paths: list[str]
) -> str | None:
    """Check if a 'find' command uses -delete on paths outside workspace."""
    if "-delete" not in args:
        return None

    # Extract search roots (args before any flag)
    roots: list[str] = []
    for arg in args:
        if arg.startswith("-") or arg in ("!", "(", ")"):
            break
        roots.append(arg)
    if not roots:
        roots = ["."]

    for root in roots:
        resolved = _resolve_path(root, cwd)
        if not _is_within_workspace(resolved, workspace_paths):
            return (
                f"⚠️ Blocked: 'find -delete' in '{root}' (resolves to '{resolved}') "
                f"which is outside the workspace."
            )
    return None


def _check_dd_target(args: list[str]) -> str | None:
    """Check if 'dd' writes to a block device."""
    for arg in args:
        if arg.startswith("of="):
            target = arg[3:]
            if target.startswith("/dev/"):
                return (
                    f"⚠️ Blocked: 'dd' writes to block device '{target}'. "
                    f"This could destroy disk data."
                )
    return None


def _check_chmod_danger(args: list[str]) -> str | None:
    """Check for chmod operations on root-level paths."""
    has_recursive = "-R" in args or "--recursive" in args
    non_flag_args = [a for a in args if not a.startswith("-")]

    if not has_recursive or len(non_flag_args) < 2:
        return None

    # non_flag_args[0] is the mode, rest are paths
    for path_arg in non_flag_args[1:]:
        if path_arg == "/" or path_arg.startswith("/etc") or path_arg.startswith("/usr"):
            return (
                f"⚠️ Blocked: 'chmod -R' on system path '{path_arg}'. "
                f"This could break system permissions."
            )
    return None


class _ASTWalker:
    """
    Walk a tree-sitter bash AST and collect security findings.

    The walker visits every node recursively. For each 'command' node it
    extracts the command name and arguments, then applies risk rules.
    """

    def __init__(self, script: str, cwd: str, workspace_paths: list[str]):
        self.script = script
        self.cwd = cwd
        self.workspace_paths = workspace_paths
        self.findings: list[str] = []  # human-readable block reasons
        self.risky_snippets: list[str] = []  # the actual command text

    def walk(self, node: Any) -> None:
        """Recursively walk the AST."""
        # 1. Check for syntax errors in the model's output
        if node.type == "ERROR":
            snippet = _node_text(node)[:80]
            self.findings.append(
                f"⚠️ Shell syntax error detected: '{snippet}'. "
                f"The generated script may be malformed."
            )
            self.risky_snippets.append(snippet)
            return  # don't recurse into error nodes

        # 2. Check command nodes
        if node.type == "command":
            self._check_command(node)

        # 3. Check pipelines for remote-code-execution patterns
        if node.type == "pipeline":
            self._check_pipeline(node)

        # 4. Recurse into children
        for child in node.children:
            self.walk(child)

    def _check_command(self, node: Any) -> None:
        """Analyze a single command node."""
        cmd_name = _get_command_name(node)
        if not cmd_name:
            return

        # Strip path prefix (e.g., /usr/bin/rm -> rm)
        base_name = os.path.basename(cmd_name)
        args = _get_command_args(node)

        # Handle sudo: treat the real command as the one after sudo
        if base_name == "sudo":
            # Find the actual command after sudo flags
            real_args = []
            found_cmd = False
            for arg in args:
                if not found_cmd:
                    if arg.startswith("-"):
                        continue
                    base_name = os.path.basename(arg)
                    found_cmd = True
                else:
                    real_args.append(arg)
            if not found_cmd:
                return
            args = real_args

        # ── Always-dangerous commands ──
        if base_name in _ALWAYS_DANGEROUS:
            snippet = _node_text(node)[:100]
            self.findings.append(
                f"⚠️ Blocked: '{base_name}' is a destructive system command. "
                f"Full command: '{snippet}'"
            )
            self.risky_snippets.append(snippet)
            return

        # ── Workspace-scoped commands ──
        if base_name in _WORKSPACE_SCOPED:
            if base_name == "rm":
                reason = _check_rm_targets(args, self.cwd, self.workspace_paths)
                if reason:
                    self.findings.append(reason)
                    self.risky_snippets.append(_node_text(node)[:100])

        # ── find -delete ──
        if base_name == "find":
            reason = _check_find_delete(args, self.cwd, self.workspace_paths)
            if reason:
                self.findings.append(reason)
                self.risky_snippets.append(_node_text(node)[:100])

        # ── dd to block device ──
        if base_name == "dd":
            reason = _check_dd_target(args)
            if reason:
                self.findings.append(reason)
                self.risky_snippets.append(_node_text(node)[:100])

        # ── chmod -R on system paths ──
        if base_name == "chmod":
            reason = _check_chmod_danger(args)
            if reason:
                self.findings.append(reason)
                self.risky_snippets.append(_node_text(node)[:100])

        # ── eval (opaque execution — can't see what's inside) ──
        if base_name == "eval":
            snippet = _node_text(node)[:100]
            self.findings.append(
                f"⚠️ Blocked: 'eval' executes arbitrary code that cannot be "
                f"statically analyzed. Command: '{snippet}'"
            )
            self.risky_snippets.append(snippet)

    def _check_pipeline(self, node: Any) -> None:
        """
        Detect «curl/wget ... | bash/sh» remote code execution patterns.

        In a pipeline, if the left side fetches from the network and the
        right side is a shell executor, this is a classic supply-chain attack.
        """
        commands_in_pipe: list[tuple[str, Any]] = []
        for child in node.children:
            if child.type == "command":
                name = _get_command_name(child)
                if name:
                    commands_in_pipe.append((os.path.basename(name), child))

        if len(commands_in_pipe) < 2:
            return

        # Check if any fetch command pipes into a shell executor
        for i in range(len(commands_in_pipe) - 1):
            fetch_name, _ = commands_in_pipe[i]
            exec_name, exec_node = commands_in_pipe[i + 1]
            if (
                fetch_name in _NETWORK_FETCH_COMMANDS
                and exec_name in _SHELL_EXECUTORS
            ):
                snippet = _node_text(node)[:120]
                self.findings.append(
                    f"⚠️ Blocked: detected remote code execution pattern "
                    f"'{fetch_name} ... | {exec_name}'. "
                    f"Full pipeline: '{snippet}'"
                )
                self.risky_snippets.append(snippet)


# ── Public API ───────────────────────────────────────────────────────────────

def audit_bash_command(
    script: str,
    cwd: str = ".",
    workspace_paths: list[str] | None = None,
) -> BashGuardVerdict:
    """
    Audit a bash command using AST analysis.

    This is the main entry point that replaces the old regex-based
    ``_check_delete_guard()``. It parses the script into a syntax tree,
    walks every node, and returns a verdict.

    Args:
        script: The shell command/script to audit.
        cwd: Current working directory (for resolving relative paths).
        workspace_paths: List of allowed workspace root paths.

    Returns:
        BashGuardVerdict — check ``.allowed`` to see if the command should run.
    """
    if not script or not script.strip():
        return BashGuardVerdict(allowed=True)

    ws = workspace_paths or []

    # ── Fallback if tree-sitter not available ──
    if not _HAS_TREE_SITTER or _parser is None:
        return _legacy_guard(script, cwd, ws)

    # ── Parse into AST ──
    try:
        tree = _parser.parse(script.encode("utf-8"))
    except Exception as e:
        logger.warning("tree-sitter parse failed: %s — allowing command", e)
        return BashGuardVerdict(allowed=True)

    root = tree.root_node

    # ── Walk the tree ──
    walker = _ASTWalker(script, cwd, ws)
    walker.walk(root)

    if walker.findings:
        return BashGuardVerdict(
            allowed=False,
            reason="\n".join(walker.findings),
            risky_commands=walker.risky_snippets,
        )

    return BashGuardVerdict(allowed=True)


def is_tree_sitter_available() -> bool:
    """Check if tree-sitter-bash is installed and functional."""
    return _HAS_TREE_SITTER


# ── Legacy fallback (reuses existing shlex logic) ────────────────────────────

import shlex

def _normalize_command_for_guard(command: str) -> str:
    return command.strip()

def _resolve_guard_path(path_token: str, cwd: str) -> str:
    expanded = os.path.expandvars(os.path.expanduser(path_token))
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(cwd, expanded))

def _is_within_any_workspace(path: str, workspace_paths: list[str]) -> bool:
    if not workspace_paths:
        return True
    abs_path = os.path.abspath(os.path.expanduser(path))
    for workspace in workspace_paths:
        abs_workspace = os.path.abspath(os.path.expanduser(workspace))
        try:
            if os.path.commonpath([abs_path, abs_workspace]) == abs_workspace:
                return True
        except ValueError:
            continue
    return False

def _extract_wrapped_shell_command(tokens: list[str]) -> str | None:
    if not tokens:
        return None

    idx = 0
    if tokens[0] == "env":
        idx = 1
        while idx < len(tokens) and "=" in tokens[idx] and not tokens[idx].startswith("-"):
            idx += 1
        if idx >= len(tokens):
            return None

    exe = os.path.basename(tokens[idx])
    if exe in {"bash", "sh", "zsh"}:
        for i in range(idx + 1, len(tokens) - 1):
            if tokens[i] in {"-c", "-lc"}:
                return tokens[i + 1]
    return None

def _check_delete_guard(
    command: str, cwd: str, workspace_paths: list[str]
) -> str | None:
    normalized = _normalize_command_for_guard(command)
    if not normalized:
        return None

    try:
        tokens = shlex.split(normalized, posix=True)
    except ValueError:
        return None

    wrapped = _extract_wrapped_shell_command(tokens)
    if wrapped:
        return _check_delete_guard(wrapped, cwd, workspace_paths)

    if not tokens:
        return None

    executable = os.path.basename(tokens[0])

    if executable == "rm":
        target_tokens = []
        after_double_dash = False
        for token in tokens[1:]:
            if token == "--":
                after_double_dash = True
                continue
            if not after_double_dash and token.startswith("-"):
                continue
            target_tokens.append(token)

        for target in target_tokens:
            resolved = _resolve_guard_path(target, cwd)
            if not _is_within_any_workspace(resolved, workspace_paths):
                return (
                    f"Blocked destructive delete outside workspace: '{target}' "
                    f"resolves to '{resolved}'."
                )

    if executable == "find" and "-delete" in tokens[1:]:
        search_roots = []
        for token in tokens[1:]:
            if token in {"-delete", "!", "(", ")"}:
                break
            if token.startswith("-"):
                break
            search_roots.append(token)

        if not search_roots:
            search_roots = ["."]

        for root in search_roots:
            resolved = _resolve_guard_path(root, cwd)
            if not _is_within_any_workspace(resolved, workspace_paths):
                return (
                    f"Blocked destructive delete outside workspace: find root '{root}' "
                    f"resolves to '{resolved}'."
                )

    return None

def _legacy_guard(
    command: str, cwd: str, workspace_paths: list[str]
) -> BashGuardVerdict:
    reason = _check_delete_guard(command, cwd, workspace_paths)
    if reason:
        return BashGuardVerdict(
            allowed=False,
            reason=reason,
            risky_commands=[command[:100]],
        )
    return BashGuardVerdict(allowed=True)