"""Bounded opt-in Codex MCP task, separate from read-only analysis roles.

Server and tool come from a trusted local allowlist, never from model output.
The source configuration remains outside the result and the standard
delegation contract remains unchanged.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
from urllib.parse import urlsplit

MAX_TASK_BYTES = 4000
MAX_OUTPUT_BYTES = 262144
# This is an operator-reviewed server/tool combination.  The server's
# semantics and authentication must still be verified before production use.
ALLOWED = {"n8n": frozenset({"n8n_health_check"})}
CODEX_CONFIG = Path.home() / ".codex/config.toml"


def run(server: str, tool: str, task: str, *, seconds: int = 75,
        config_path: Path | None = None, executable: str = "codex") -> dict:
    if server not in ALLOWED or tool not in ALLOWED[server]:
        raise ValueError("Server/tool pair is not in the local allowlist")
    if not isinstance(task, str) or not task.strip() or len(task.encode()) > MAX_TASK_BYTES:
        raise ValueError("Task must have 1..4000 UTF-8 bytes")
    if type(seconds) is not int or not 1 <= seconds <= 120:
        raise ValueError("seconds must be between 1 and 120")
    config = tomllib.loads((config_path or CODEX_CONFIG).read_text())
    server_config = config.get("mcp_servers", {}).get(server, {})
    url = server_config.get("url")
    if not isinstance(url, str):
        raise ValueError("Configured server URL is missing")
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ValueError("MCP URL must not contain credentials, query or fragment")
    if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Plain HTTP MCP must be loopback")
    overrides = [
        "-c", "mcp_servers." + server + ".url=" + json.dumps(url),
        "-c", "mcp_servers." + server + ".enabled_tools=" + json.dumps([tool]),
        "-c", "mcp_servers." + server + ".required=true",
    ]
    argv = [executable, "exec", "--ignore-user-config", *overrides,
            "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
            "--json", "-"]
    prompt = ("Use only the explicitly configured " + server + " MCP tool " + tool +
              ". Do not call other tools, execute shell commands, modify data or contact "
              "other services. Report observed results and errors accurately.\nTASK:\n" + task)
    # Never persist argv, credentials, raw stderr, tool arguments or responses.
    try:
        with tempfile.TemporaryDirectory(prefix="harness2-codex-mcp-") as directory:
            process = subprocess.run(argv, input=prompt, text=True, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, timeout=seconds, check=False,
                                     cwd=directory)
    except subprocess.TimeoutExpired:
        return {"state": "timed_out", "server": server, "tool": tool,
                "invocation_verified": False}
    if len(process.stdout.encode()) > MAX_OUTPUT_BYTES:
        return {"state": "output_limit", "server": server, "tool": tool,
                "invocation_verified": False}
    events = []
    for line in process.stdout.splitlines():
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                events.append(value)
        except (ValueError, TypeError):
            continue
    completed = any(e.get("type") == "turn.completed" for e in events)
    invocations = []
    for event in events:
        item = event.get("item", {})
        if event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call":
            invocations.append(item)
    observed = [i for i in invocations if i.get("server") == server and i.get("tool") == tool]
    failed = any(i.get("error") is not None or i.get("status") != "completed"
                 or (isinstance(i.get("result"), dict)
                     and (i["result"].get("isError") is True or i["result"].get("is_error") is True))
                 for i in observed)
    verified = process.returncode == 0 and completed and bool(observed) and not failed
    errors = " ".join(str(item.get("error") or "") for item in observed).lower()
    if verified:
        state = "completed"
    elif any(term in errors for term in ("authrequired", "unauthorized", "authentication required", "401")):
        state = "authentication_required"
    elif "approval" in errors:
        state = "approval_required"
    elif failed:
        state = "tool_failed"
    elif process.returncode:
        state = "mcp_unavailable"
    else:
        state = "tool_not_verified"
    return {"state": state,
            "server": server, "tool": tool, "invocation_verified": verified,
            "turn_completed": completed, "exit_code": process.returncode}


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True)
    parser.add_argument("--tool", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--seconds", type=int, default=75)
    args = parser.parse_args()
    try:
        result = run(args.server, args.tool, args.task, seconds=args.seconds)
    except (ValueError, OSError) as error:
        result = {"state": "invalid", "error": str(error)[:300]}
    print(json.dumps(result))
    return 0 if result["state"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
