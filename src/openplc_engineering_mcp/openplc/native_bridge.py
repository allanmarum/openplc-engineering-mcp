"""Invoke the pinned OpenPLC implementation with a narrow JSON data boundary.

Only administrator configuration selects the executable and native source.
The project directory is never used as a module resolution root.
"""

import hashlib
import json
import os
import shutil
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

Operation = Literal[
    "parse_variables", "parse_datatype", "roundtrip_datatype", "roundtrip_pou",
    "pou_identity", "inspect_pou_header", "validate_declarations", "serialize_pou", "parse_graphical_body",
    "builtin_catalog", "library_catalog", "build_graph", "project_model", "configuration_projection",
    "library_manifest", "library_references", "library_selection",
    "namespace_collision", "language_vocabulary", "call_bindings",
]
_PIN = "cc4b3bf874628deae0cdf71bc1ac20ec18ee342a"
_LOCK_SHA = "fb3943fd0d0f2652c281c915421fb0b8ec6c549ca2ad802dca8c405e3f78a823"
_NODE_VERSION = "v22.23.5"
_STRUCPP_VERSION = "0.8.1"
_MAX_REQUEST = 8 * 1024 * 1024
_TIMEOUT = 30
_CACHE_ENTRIES = 128
_CACHE_ITEM_LIMIT = 64 * 1024
_CACHE_LOCK = threading.Lock()
# Immutable serialized results: callers cannot mutate a cached model.
_CACHE: OrderedDict[tuple[Path, str, str], str] = OrderedDict()


def _environment() -> dict[str, str]:
    return {
        key: value for key, value in os.environ.items()
        if not (key.startswith("TS_NODE_") or key in {"NODE_OPTIONS", "NODE_PATH"})
    }


def _configuration() -> tuple[Path, str]:
    configured = os.environ.get("OPENPLC_MCP_NATIVE_ROOT")
    if not configured or not Path(configured).is_absolute():
        raise ToolError("Native OpenPLC bridge requires an absolute OPENPLC_MCP_NATIVE_ROOT")
    root = Path(configured).resolve()
    node = os.environ.get("OPENPLC_MCP_NODE") or shutil.which("node")
    if not node or not Path(node).is_absolute():
        raise ToolError("Native OpenPLC bridge requires the pinned Node executable")
    try:
        # Validate trusted installation identity before executing its modules.
        revision = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        version = subprocess.run(
            [node, "--version"], capture_output=True, text=True, timeout=5, check=True, env=_environment(),
        ).stdout.strip()
        lock_hash = hashlib.sha256((root / "package-lock.json").read_bytes()).hexdigest()
        compiler_version = json.loads(
            (root / "node_modules" / "strucpp" / "package.json").read_text(encoding="utf-8")
        )["version"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise ToolError("Native OpenPLC bridge installation is unavailable or invalid") from exc
    if (revision != _PIN or dirty or lock_hash != _LOCK_SHA
            or version != _NODE_VERSION or compiler_version != _STRUCPP_VERSION):
        raise ToolError("Native OpenPLC bridge installation does not match the pinned validation environment")
    return root, node


def invoke_native(operation: Operation, source: str, **fields: str) -> Any:
    """Run a fixed operation; native diagnostics are errors, never fallback parses."""
    expected_fields = {
        "parse_variables": set(),
        "parse_datatype": {"name"},
        "roundtrip_datatype": {"name"},
        "roundtrip_pou": {"language", "kind"},
        "pou_identity": {"language", "kind"},
        "inspect_pou_header": {"kind", "documentation"},
        "validate_declarations": set(),
        "serialize_pou": {"name", "kind", "language", "return_type", "documentation", "body"},
        "parse_graphical_body": {"language"},
        "builtin_catalog": set(),
        "library_catalog": set(),
        "library_manifest": set(),
        "library_references": set(),
        "library_selection": set(),
        "namespace_collision": {"name"},
        "language_vocabulary": set(),
        "build_graph": {"name", "kind", "language", "spec"},
        "project_model": {"query", "kind"},
        "call_bindings": set(),
        "configuration_projection": {"scope"},
    }
    if operation not in expected_fields:
        raise ToolError("Unsupported native bridge operation")
    if fields.keys() != expected_fields[operation]:
        raise ToolError("Invalid native bridge operation parameters")
    request = json.dumps({"protocol": 1, "operation": operation, "source": source, **fields})
    if len(request.encode("utf-8")) > _MAX_REQUEST:
        raise ToolError("Native OpenPLC bridge request exceeds the size limit")
    root, node = _configuration()
    # Check installation even on a hit. Never cache failure or a mutable object.
    # Full project and communication requests can contain persisted credentials.
    cacheable = (
        operation not in {"build_graph", "project_model", "call_bindings"}
        and (len(request) <= _CACHE_ITEM_LIMIT or operation == "library_manifest")
        and not (operation == "configuration_projection" and fields.get("scope") == "communication")
    )
    # Archives can contain large source bodies; retain only a bounded manifest
    # projection keyed by the exact request digest, not the archive contents.
    cache_key = (
        "library-manifest:" + hashlib.sha256(request.encode("utf-8")).hexdigest()
        if operation == "library_manifest" else request
    )
    key = (root, node, cache_key)
    if cacheable:
        with _CACHE_LOCK:
            if key in _CACHE:
                _CACHE.move_to_end(key)
                return json.loads(_CACHE[key])
    script = Path(__file__).with_name("native_bridge.cjs")
    # Ignore ambient Node injection and ts-node overrides.
    env = _environment()
    try:
        completed = subprocess.run(
            [node, str(script), str(root)], input=request, capture_output=True,
            encoding="utf-8", timeout=_TIMEOUT, cwd=root, env=env, check=False,
        )
        response = json.loads(completed.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ToolError("Native OpenPLC bridge failed or returned an invalid response") from exc
    if not isinstance(response, dict) or response.get("protocol") != 1:
        raise ToolError("Invalid native OpenPLC bridge response")
    if response.get("ok") is False and isinstance(response.get("error"), str):
        raise ToolError(response["error"])
    if completed.returncode or response.get("ok") is not True or "result" not in response:
        raise ToolError("Native OpenPLC bridge failed")
    result = response["result"]
    if cacheable:
        serialized = json.dumps(result)
        if len(serialized) <= _CACHE_ITEM_LIMIT:
            with _CACHE_LOCK:
                _CACHE[key] = serialized
                _CACHE.move_to_end(key)
                while len(_CACHE) > _CACHE_ENTRIES:
                    _CACHE.popitem(last=False)
    return result
