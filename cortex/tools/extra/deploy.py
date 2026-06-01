"""Web app deployment and preview server tools."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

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
