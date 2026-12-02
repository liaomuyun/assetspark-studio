"""Standard-library MCP server. Tool handlers take keyword arguments; readers take none."""
import base64
import inspect
import json
import sys
from contextlib import redirect_stdout
from copy import deepcopy
from typing import Any, Dict, List, Optional

PROTOCOL_VERSION = "2024-11-05"


def build_client_config(server_key: str, python_exe: str, script_path: str, cwd: str) -> Dict[str, Any]:
    return {"mcpServers": {server_key: {"command": str(python_exe), "args": [str(script_path)], "cwd": str(cwd)}}}


class _RPCError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _dumps(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class MCPServerKernel:
    build_client_config = staticmethod(build_client_config)

    def __init__(self, name: str, version: str, protocol_version: str = PROTOCOL_VERSION):
        self.name = name
        self.version = version
        self.protocol_version = protocol_version
        self._tools = {}
        self._resources = {}

    def register_tool(self, name, description, input_schema, handler):
        if name in self._tools or not callable(handler) or not isinstance(input_schema, dict):
            raise ValueError(f"Invalid or duplicate tool: {name}")
        self._tools[name] = (dict(name=name, description=description, inputSchema=deepcopy(input_schema)), handler)

    def register_resource(self, uri, name, description, mime_type, reader):
        if uri in self._resources or not callable(reader):
            raise ValueError(f"Invalid or duplicate resource: {uri}")
        self._resources[uri] = (dict(uri=uri, name=name, description=description, mimeType=mime_type), reader)

    def list_tools(self) -> List[Dict[str, Any]]:
        return [deepcopy(self._tools[k][0]) for k in sorted(self._tools)]

    def _dispatch(self, method, params):
        if method == "initialize":
            return dict(protocolVersion=self.protocol_version, capabilities={"tools": {}, "resources": {}},
                        serverInfo={"name": self.name, "version": self.version})
        if method in ("ping", "notifications/initialized"):
            return {}
        if method == "tools/list":
            return {"tools": self.list_tools()}
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in self._tools:
                raise _RPCError(-32602, f"Unknown tool: {name}")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                raise _RPCError(-32602, "Tool arguments must be an object")
            handler = self._tools[name][1]
            try:
                inspect.signature(handler).bind(**arguments)
            except TypeError as exc:
                raise _RPCError(-32602, str(exc)) from exc
            except ValueError:
                pass  # Some extension callables do not expose a Python signature.
            try:
                result = handler(**arguments)
                structured = result if isinstance(result, dict) else {"result": result}
                text = result if isinstance(result, str) else _dumps(result)
                return dict(content=[dict(type="text", text=text)], structuredContent=structured, isError=False)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                return dict(content=[dict(type="text", text=message)], structuredContent={"error": message}, isError=True)
        if method == "resources/list":
            return {"resources": [deepcopy(self._resources[k][0]) for k in sorted(self._resources)]}
        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or uri not in self._resources:
                raise _RPCError(-32002, f"Unknown resource: {uri}")
            meta, reader = self._resources[uri]
            value = reader()
            content = dict(uri=uri, mimeType=meta["mimeType"])
            if isinstance(value, bytes):
                content["blob"] = base64.b64encode(value).decode("ascii")
            else:
                content["text"] = value if isinstance(value, str) else _dumps(value)
            return {"contents": [content]}
        raise _RPCError(-32601, f"Unknown method: {method}")

    def handle_rpc(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
            return _error(None, -32600, "Invalid Request")
        request_id = payload.get("id")
        if request_id is not None and type(request_id) not in (str, int):
            return _error(None, -32600, "Invalid request id")
        try:
            params = payload.get("params", {})
            if not isinstance(params, dict):
                raise _RPCError(-32602, "Expected named parameters")
            result = self._dispatch(payload["method"], params)
            response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except _RPCError as exc:
            response = _error(request_id, exc.code, str(exc))
        except Exception as exc:
            response = _error(request_id, -32603, f"{type(exc).__name__}: {exc}")
        return response if "id" in payload else None

    def run_stdio(self):
        """Mirror each request's framing and count UTF-8 bytes. Reserve stdout for RPC."""
        source, sink = sys.stdin.buffer, sys.stdout.buffer
        with redirect_stdout(sys.stderr):
            while True:
                line = source.readline()
                if not line:
                    return
                if not line.strip():
                    continue
                framed = line.lower().startswith(b"content-length:")
                try:
                    body = line
                    if framed:
                        length = line.partition(b":")[2].strip()
                        if not length.isdigit():
                            raise ValueError("Invalid Content-Length")
                        while True:
                            header = source.readline()
                            if not header:
                                raise EOFError("Truncated headers")
                            if not header.strip():
                                break
                        body = source.read(int(length))
                        if len(body) != int(length):
                            raise EOFError("Truncated body")
                    response = self.handle_rpc(json.loads(body.decode("utf-8")))
                except (ValueError, EOFError, RecursionError, OverflowError) as exc:
                    response = _error(None, -32700, f"Parse error: {exc}")
                if response is not None:
                    encoded = _dumps(response).encode("utf-8", errors="backslashreplace")
                    if framed:
                        sink.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
                    else:
                        sink.write(encoded + b"\n")
                    sink.flush()
