"""MCP over Streamable HTTP, stateless: one JSON-RPC message per POST, one
JSON response, no sessions.  See the mcp-endpoint spec."""

from __future__ import annotations

from typing import Any, Protocol

SERVER = {"name": "manicule-cloud-lean", "version": "0.1.0"}
SUPPORTED_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"]

FULL_MATHLIB = {
    "type": "boolean",
    "description": "Check against all of Mathlib instead of the default imports. The first such check after "
    "the service starts can take minutes.",
    "default": False,
}

TOOLS = [
    {
        "name": "lean_check",
        "description": "Check Lean 4 code against Mathlib. Imports are fixed: Mathlib.Tactic and "
        "Mathlib.Analysis.SpecialFunctions.Integrals.Basic (or all of Mathlib with full_mathlib), so the code "
        "must not contain import or module lines. Returns whether it compiled without errors, Lean's messages "
        "with line and column (counted from the first line of the code), and the goal left at each sorry. "
        "Each check starts fresh: nothing from earlier checks is visible.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Lean 4 code, at most 64 KB"},
                "full_mathlib": FULL_MATHLIB,
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lean_verify",
        "description": "Verify that a proof proves a statement. Verified only if `theorem t : statement := proof` "
        "compiles, uses no sorry, and depends on no axioms beyond propext, Classical.choice and Quot.sound "
        "(so native_decide fails). The statement and proof may not declare anything, extend Lean's syntax or "
        "run commands. Returns verified, a reason, the axioms used and Lean's messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "statement": {"type": "string", "description": "A Lean proposition, such as ∀ n : ℕ, n + 0 = n"},
                "proof": {"type": "string", "description": "A term, or a tactic block starting with `by`"},
                "full_mathlib": FULL_MATHLIB,
            },
            "required": ["statement", "proof"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lean_search",
        "description": "Find Mathlib names, such as lemmas to use in a proof, in the default imports. Each of "
        "queries is 1 to 4 fragments; a name matches when it contains every fragment, ignoring case. Mathlib names "
        'follow its naming conventions, so ["int", "even", "pow"] finds Int.even_pow. Returns one list per query '
        'of "name : statement", shortest names first. Where semantic search is on (see lean_status), query finds '
        'lemmas by what they say: write it as a Lean statement, such as "Real.exp (x + y) = Real.exp x * '
        'Real.exp y" (plain English finds about half as many); matches then ranks those hits merged with the '
        "name matches. Takes milliseconds and doesn't wait for checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 4,
                        "items": {"type": "string", "pattern": "^[A-Za-z0-9_.']{1,64}$"},
                    },
                    "description": "Up to 10 queries, each a list of name fragments",
                },
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 500,
                    "description": "What the lemma says, as a Lean statement; needs semantic search on this "
                    "deployment (see lean_status)",
                },
                "statements": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "items": {"type": "string", "minLength": 1, "maxLength": 500},
                    "description": "Several queries' worth of Lean statements in one call, in place of query; "
                    "matches_by_statement then has one list per statement",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "lean_status",
        "description": "Report whether the Lean service is stopped, starting, installing or ready, without running "
        "Lean. Unless start is false, also starts a stopped service and returns without waiting: call it when "
        "a session begins, so the service is ready by the time a check is needed.",
        "inputSchema": {
            "type": "object",
            "properties": {"start": {"type": "boolean", "default": True}},
            "additionalProperties": False,
        },
    },
]

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602


class Tools(Protocol):
    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def handle(message: Any, tools: Tools) -> dict[str, Any] | None:
    """The response to one JSON-RPC message, or None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST, "Invalid request")
    method = message["method"]
    if "id" not in message:
        return None  # notifications, such as notifications/initialized
    id_ = message["id"]
    params = message.get("params") or {}
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER,
                "instructions": "Lean 4 and Mathlib checking. Call lean_status when a session starts to warm the "
                "service (a cold start takes about 15 to 30 seconds), then lean_check or lean_verify.",
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": id_, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        if name not in {tool["name"] for tool in TOOLS}:
            return error(id_, INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return error(id_, INVALID_PARAMS, "arguments must be an object")
        return {"jsonrpc": "2.0", "id": id_, "result": tools.call(name, arguments)}
    return error(id_, METHOD_NOT_FOUND, f"Method not found: {method}")
