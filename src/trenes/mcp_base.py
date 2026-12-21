import functools
import json
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from trenes.core.errors import TrenesError

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
LOCAL_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                  open_world_hint=False)
CHANGES = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)
REFRESHES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
SETS = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

INSTRUCTIONS = (
    "Search, plan and prepare train trips in Spain: Renfe, Ouigo and Iryo. Amounts are in cents and cover all "
    "travellers. Tools that change state return only a preview until confirm is true. Ask the user before you set "
    "confirm to true. The purchase tool never opens a browser: the user runs the command it returns."
)

server = MCPServer("trenes", instructions=INSTRUCTIONS)


def failure(error: TrenesError) -> ToolError:
    return ToolError(json.dumps({"error": error.to_dict()}, ensure_ascii=False))


def tool[**P, R](annotations: ToolAnnotations, name: str | None = None) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def register(function: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(function)
        def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return function(*args, **kwargs)
            except TrenesError as error:
                raise failure(error) from error

        server.tool(name=name, annotations=annotations)(guarded)
        return guarded

    return register


def preview(action: str, arguments: dict, **details: Any) -> dict[str, Any]:
    return {"preview": True, "applied": False, "action": action, "arguments": arguments, **details,
            "next": "Show this to the user. Call again with confirm=true to apply it."}


def given(**values: Any) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v not in (None, False)}
