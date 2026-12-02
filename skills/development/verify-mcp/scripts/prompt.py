"""Send one prompt to Codex or Claude Code with only a throwaway server attached.

    python3 skills/development/verify-mcp/scripts/prompt.py {codex|claude} URL "PROMPT"

URL is the one serve.py printed. The server is attached for this single run and
never written to the agent's saved configuration. The agent starts in an empty
temporary directory without local write tools, and has 5 minutes.

It prints the tool calls the agent made, its final reply, and the path of the
full transcript. The reply is the agent's own claim: check what the server
stores with call_mcp.py before believing it.

Each agent is started without your own agent environment as far as its CLI
allows while still using your saved login. Claude Code: no settings, hooks,
plugins, skills, commands or other MCP servers. Codex: no config.toml, saved MCP
servers, apps, plugins, hooks, memories or rules; it has no switch for your
global AGENTS.md or personal skills and still loads both.
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SERVER = "umbod"
TIMEOUT_SECONDS = 300
TOKEN = "verify-mcp-lab"  # The administrator server's sign-in; the ordinary server ignores it.
TOKEN_VARIABLE = "VERIFY_MCP_LAB_TOKEN"


def codex_command(url: str, prompt: str) -> list[str]:
    return [
        "codex", "exec",
        "--ignore-user-config", "--ignore-rules",
        "--disable", "apps", "--disable", "plugins", "--disable", "hooks", "--disable", "memories",
        "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--json",
        "-c", f"mcp_servers.{SERVER}.url={json.dumps(url)}",
        "-c", f'mcp_servers.{SERVER}.bearer_token_env_var="{TOKEN_VARIABLE}"',
        # Without this, exec refuses every MCP tool call that is not read-only.
        "-c", f'mcp_servers.{SERVER}.default_tools_approval_mode="approve"',
        "--", prompt,
    ]


def claude_command(url: str, prompt: str) -> list[str]:
    servers = {"mcpServers": {SERVER: {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {TOKEN}"}}}}
    resources = "ListMcpResourcesTool,ReadMcpResourceTool"
    return [
        "claude", "--print",
        # Not --safe-mode, which also drops the --mcp-config server; not --bare, which cannot use a saved login.
        "--setting-sources", "", "--disable-slash-commands",
        "--strict-mcp-config", "--mcp-config", json.dumps(servers),
        "--tools", f"Read,Glob,Grep,ToolSearch,{resources}",
        "--allowedTools", f"mcp__{SERVER},{resources}",
        "--no-session-persistence", "--output-format", "stream-json", "--verbose",
        "--", prompt,
    ]


COMMANDS = {"codex": codex_command, "claude": claude_command}


def run(command: list[str], transcript: Path) -> tuple[int | None, float]:
    """Run the agent in an empty directory; the exit code is None when it ran out of time."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="verify-mcp-") as workdir, transcript.open("wb") as output:
        process = subprocess.Popen(
            command, cwd=workdir, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            env=os.environ | {TOKEN_VARIABLE: TOKEN}, start_new_session=True,
        )
        try:
            exit_code: int | None = process.wait(TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            exit_code = None
        finally:
            # The agent may have left children behind, so stop its whole process group.
            for stop in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, stop)
                    process.wait(5)
                    time.sleep(0.5)
                except (ProcessLookupError, PermissionError):
                    break
                except subprocess.TimeoutExpired:
                    continue
    return exit_code, time.monotonic() - started


def events(transcript: Path) -> list[dict]:
    lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    return [json.loads(line) for line in lines if line.startswith("{")]


def summary(agent: str, transcript: Path) -> tuple[list[str], str]:
    """The agent's tool calls and its final reply, read from its JSON event stream."""
    calls: list[str] = []
    reply = ""
    for event in events(transcript):
        if agent == "codex" and event.get("type") == "item.completed":
            item = event["item"]
            if item["type"] == "mcp_tool_call":
                calls.append(f"{item['tool']} {json.dumps(item['arguments'])}" + (" -> failed" if item.get("error") else ""))
            elif item["type"] == "agent_message":
                reply = item["text"]
        elif agent == "claude" and event.get("type") == "assistant":
            for block in event["message"]["content"]:
                if block.get("type") == "tool_use":
                    calls.append(f"{block['name'].removeprefix(f'mcp__{SERVER}__')} {json.dumps(block['input'])}")
        elif agent == "claude" and event.get("type") == "result":
            reply = str(event.get("result", ""))
    return calls, reply


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("agent", choices=sorted(COMMANDS))
    parser.add_argument("url", help="the URL serve.py printed")
    parser.add_argument("prompt")
    arguments = parser.parse_args()

    handle, name = tempfile.mkstemp(prefix=f"verify-mcp-{arguments.agent}-", suffix=".jsonl")
    os.close(handle)
    transcript = Path(name)
    exit_code, seconds = run(COMMANDS[arguments.agent](arguments.url, arguments.prompt), transcript)
    calls, reply = summary(arguments.agent, transcript)

    ended = "ran out of time" if exit_code is None else f"exit code {exit_code}"
    print(f"{arguments.agent}: {ended}, {seconds:.0f}s")
    print("Tool calls:" if calls else "Tool calls: none")
    for call in calls:
        print(f"  {call if len(call) <= 300 else call[:300] + '...'}")
    print(f"Reply (the agent's claim, not evidence):\n  {reply or '(none)'}")
    print(f"Transcript: {transcript}")
    return 0 if exit_code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
