"""Use a throwaway server's tools and resources yourself, from the command line.

Run from the repository root, with the URL serve.py printed:

    uv run --project umbod/api python skills/development/verify-mcp/scripts/call_mcp.py URL tools
    uv run --project umbod/api python skills/development/verify-mcp/scripts/call_mcp.py URL call TOOL ['JSON arguments']
    uv run --project umbod/api python skills/development/verify-mcp/scripts/call_mcp.py URL read RESOURCE_URI

Use it to put the server in a starting state before prompting an agent, and to
look at what the server stores afterwards. On the ordinary server you act as the
same test user as the agent, so you see what it can see.

`tools` prints each tool's name and description. `call` prints the tool's result
as JSON and exits 1 when the tool reports an error. `read` prints the resource's
metadata (for a file, its revision) and then its content.
"""

import argparse
import asyncio
import json
import sys

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

TOKEN = "verify-mcp-lab"  # The administrator server's sign-in; the ordinary server ignores it.


async def run(arguments: argparse.Namespace) -> int:
    async with Client(StreamableHttpTransport(arguments.url, auth=TOKEN)) as client:
        if arguments.action == "tools":
            for tool in await client.list_tools():
                print(f"{tool.name}\n  {tool.description}\n")
            return 0
        if arguments.action == "call":
            result = await client.call_tool(arguments.target, json.loads(arguments.json or "{}"), raise_on_error=False)
            text = "\n".join(block.text for block in result.content if hasattr(block, "text"))
            if result.is_error:
                print(f"ERROR\n{text}")
                return 1
            print(json.dumps(result.structured_content, indent=2) if result.structured_content is not None else text)
            return 0
        for content in await client.read_resource(arguments.target):
            print(f"meta: {json.dumps(content.meta)}")
            print(content.text if hasattr(content, "text") else f"[base64] {content.blob}")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", help="the URL serve.py printed")
    parser.add_argument("action", choices=("tools", "call", "read"))
    parser.add_argument("target", nargs="?", help="the tool name for call, or the resource URI for read")
    parser.add_argument("json", nargs="?", help="the tool's arguments as a JSON object")
    arguments = parser.parse_args()
    if arguments.action != "tools" and not arguments.target:
        parser.error(f"{arguments.action} needs a {'tool name' if arguments.action == 'call' else 'resource URI'}")
    return asyncio.run(run(arguments))


if __name__ == "__main__":
    sys.exit(main())
