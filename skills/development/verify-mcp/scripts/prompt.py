"""Send one prompt to Codex or Claude Code with only a throwaway server attached.

    python3 skills/development/verify-mcp/scripts/prompt.py {codex|claude} URL "PROMPT"

URL is the one serve.py printed. The agent has no local write tools and 5 minutes.

It prints the tool calls the agent made, its final reply, and the path of the
full transcript. The reply is the agent's own claim: check what the server
stores with call_mcp.py before believing it.

Every run gets a new home directory and an empty working directory, both deleted
afterwards, and none of your environment variables beyond PATH, USER and LANG.
Your own skills, instructions, settings, plugins, hooks and MCP servers are
therefore out of the agent's reach; only its login comes from you:

- Codex uses your saved login, linked into the new home.
- Claude Code cannot reach its saved login from another home. Run
  `claude setup-token` once and export the token as VERIFY_MCP_CLAUDE_TOKEN
  where non-interactive shells see it (~/.zshenv for zsh).

A Claude Code run fails if it still reports a skill, command, plugin or MCP
server other than its built-in ones and the throwaway server.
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
CLAUDE_LOGIN_VARIABLE = "VERIFY_MCP_CLAUDE_TOKEN"
KEPT_VARIABLES = ("PATH", "USER", "LANG")
CLAUDE_MODEL = "claude-fable-5-2"  # A new home has no model setting, so Claude Code would pick its own default.


def codex_command(url: str, prompt: str) -> list[str]:
    return [
        "codex", "exec",
        # These two come with the login rather than the home directory.
        "--disable", "apps", "--disable", "plugins",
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
        "claude", "--print", "--model", CLAUDE_MODEL,
        # The new home already has none of these; the flags keep it so if a later version looks elsewhere.
        "--setting-sources", "", "--disable-slash-commands",
        "--strict-mcp-config", "--mcp-config", json.dumps(servers),
        "--tools", f"Read,Glob,Grep,ToolSearch,{resources}",
        "--allowedTools", f"mcp__{SERVER},{resources}",
        "--no-session-persistence", "--output-format", "stream-json", "--verbose",
        "--", prompt,
    ]


def codex_home(home: Path) -> dict[str, str]:
    """Give Codex a new CODEX_HOME holding nothing but a link to the saved login."""
    saved = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
    if not saved.exists():
        sys.exit(f"Codex is not logged in: {saved} is missing. Run `codex login`.")
    codex = home / ".codex"
    codex.mkdir()
    (codex / "auth.json").symlink_to(saved)
    return {"CODEX_HOME": str(codex), TOKEN_VARIABLE: TOKEN}


def claude_home(home: Path) -> dict[str, str]:
    """Give Claude Code a new, empty configuration directory and the login token."""
    login = os.environ.get(CLAUDE_LOGIN_VARIABLE)
    if not login:
        sys.exit(f"{CLAUDE_LOGIN_VARIABLE} is not set. Run `claude setup-token` once and export the token under that name.")
    claude = home / ".claude"
    claude.mkdir()
    return {"CLAUDE_CONFIG_DIR": str(claude), "CLAUDE_CODE_OAUTH_TOKEN": login}


COMMANDS = {"codex": codex_command, "claude": claude_command}
HOMES = {"codex": codex_home, "claude": claude_home}


def run(agent: str, command: list[str], transcript: Path) -> tuple[int | None, float]:
    """Run the agent in a new home and an empty directory; the exit code is None when it ran out of time."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="verify-mcp-", ignore_cleanup_errors=True) as root, transcript.open("wb") as output:
        home, workdir = Path(root, "home"), Path(root, "work")
        home.mkdir()
        workdir.mkdir()
        kept = {name: os.environ[name] for name in KEPT_VARIABLES if name in os.environ}
        process = subprocess.Popen(
            command, cwd=workdir, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            env=kept | {"HOME": str(home), "TERM": "dumb"} | HOMES[agent](home), start_new_session=True,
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


def leaks(agent: str, transcript: Path) -> list[str]:
    """What Claude Code reports having loaded beyond its built-ins and the throwaway server."""
    if agent != "claude":
        return []  # Codex reports no such list.
    started = next((event for event in events(transcript) if event.get("subtype") == "init"), None)
    if started is None:
        return ["no startup report"]
    found = [f"skill {name}" for name in started["skills"]]
    found += [f"command {name}" for name in started["slash_commands"]]
    found += [f"plugin {plugin['source']}" for plugin in started["plugins"] if not plugin["source"].endswith("@builtin")]
    found += [f"MCP server {server['name']}" for server in started["mcp_servers"] if server["name"] != SERVER]
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("agent", choices=sorted(COMMANDS))
    parser.add_argument("url", help="the URL serve.py printed")
    parser.add_argument("prompt")
    arguments = parser.parse_args()

    handle, name = tempfile.mkstemp(prefix=f"verify-mcp-{arguments.agent}-", suffix=".jsonl")
    os.close(handle)
    transcript = Path(name)
    exit_code, seconds = run(arguments.agent, COMMANDS[arguments.agent](arguments.url, arguments.prompt), transcript)
    calls, reply = summary(arguments.agent, transcript)
    leaked = leaks(arguments.agent, transcript)

    ended = "ran out of time" if exit_code is None else f"exit code {exit_code}"
    print(f"{arguments.agent}: {ended}, {seconds:.0f}s")
    print("Tool calls:" if calls else "Tool calls: none")
    for call in calls:
        print(f"  {call if len(call) <= 300 else call[:300] + '...'}")
    print(f"Reply (the agent's claim, not evidence):\n  {reply or '(none)'}")
    print(f"Transcript: {transcript}")
    if leaked:
        print(f"Not a clean run, discard it. The agent loaded: {', '.join(leaked)}")
    return 0 if exit_code == 0 and not leaked else 1


if __name__ == "__main__":
    sys.exit(main())
