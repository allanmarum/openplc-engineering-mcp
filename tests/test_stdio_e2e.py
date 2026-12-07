"""Exercise the deployable MCP boundary without an OpenPLC CLI installation."""

import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import anyio
import pytest
from conftest import wait_for_cli_invocations, wait_for_process_exit
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_stdio_project_round_trip(tmp_path: Path) -> None:
    (tmp_path / "project.json").write_text(
        json.dumps({"meta": {"name": "Stdio project", "type": "plc-project"}}), encoding="utf-8"
    )
    source = "PROGRAM MAIN\nEND_PROGRAM\n"
    pou = tmp_path / "pous" / "programs" / "MAIN.st"
    pou.parent.mkdir(parents=True)
    pou.write_bytes(source.encode("utf-8"))
    (tmp_path / "pous" / "function-blocks").mkdir()
    pool = tmp_path / "library-pool"
    pool.mkdir()
    (pool / "standard.stlib").write_text(json.dumps({"manifest": {"name": "standard"}}))
    replacement = "PROGRAM MAIN\n    (* Updated through stdio: ação *)\nEND_PROGRAM\n"
    arguments = {"project_path": str(tmp_path), "pou_name": "MAIN"}
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "openplc_engineering_mcp.server"],
        cwd=tmp_path,
        env={**os.environ, "OPENPLC_MCP_WORKSPACE_ROOTS": str(tmp_path),
             "OPENPLC_MCP_LIBRARY_ROOTS": str(pool)},
    )

    # Bound protocol waits; the SDK owns and reaps the child even on failure/cancellation.
    with anyio.fail_after(30):
        async with stdio_client(server) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                assert {"validate_project", "read_pou", "update_pou"} <= {
                    tool.name for tool in listed.tools
                }

                validated = await session.call_tool("validate_project", {"project_path": str(tmp_path)})
                assert not validated.is_error
                assert validated.structured_content is not None
                assert validated.structured_content["valid"] is True
                assert validated.structured_content["name"] == "Stdio project"
                assert validated.structured_content["type"] == "plc-project"
                assert validated.structured_content["warnings"] == []
                assert validated.structured_content["content_hash"].startswith("sha256:")

                original = await session.call_tool("read_pou", arguments)
                assert not original.is_error
                assert original.structured_content is not None
                assert original.structured_content["name"] == "MAIN"
                assert original.structured_content["content"] == source
                assert original.structured_content["content_hash"] == (
                    "sha256:" + hashlib.sha256(source.encode("utf-8")).hexdigest()
                )

                updated = await session.call_tool(
                    "update_pou",
                    {
                        **arguments,
                        "content": replacement,
                        "expected_content_hash": original.structured_content["content_hash"],
                    },
                )
                assert not updated.is_error
                assert updated.structured_content is not None
                new_hash = updated.structured_content["content_hash"]
                assert new_hash != original.structured_content["content_hash"]
                assert new_hash == "sha256:" + hashlib.sha256(replacement.encode("utf-8")).hexdigest()

                reread = await session.call_tool("read_pou", arguments)
                assert not reread.is_error
                assert reread.structured_content is not None
                assert reread.structured_content["content"] == replacement
                assert reread.structured_content["content_hash"] == new_hash

                created = await session.call_tool(
                    "create_pou",
                    {
                        "project_path": str(tmp_path),
                        "pou_name": "NewBlock",
                        "pou_type": "function-block",
                        "language": "st",
                        "expected_absent": True,
                        "declarations_text": "VAR\n    flag : BOOL;\nEND_VAR",
                        "body_text": "flag := TRUE;",
                    },
                )
                assert not created.is_error, created.content
                assert created.structured_content is not None
                edited = await session.call_tool(
                    "update_pou",
                    {
                        "project_path": str(tmp_path),
                        "pou_name": "NewBlock",
                        "expected_content_hash": created.structured_content["content_hash"],
                        "body_text": "flag := FALSE;",
                    },
                )
                assert not edited.is_error, edited.content
                reread_new = await session.call_tool(
                    "read_pou", {"project_path": str(tmp_path), "pou_name": "NewBlock"}
                )
                assert not reread_new.is_error
                assert reread_new.structured_content is not None
                assert reread_new.structured_content["body_text"] == "flag := FALSE;"

                assert edited.structured_content is not None
                duplicated = await session.call_tool(
                    "duplicate_pou", {
                        "project_path": str(tmp_path), "pou_name": "NewBlock", "new_name": "CopiedBlock",
                        "expected_content_hash": edited.structured_content["content_hash"],
                        "expected_absent": True,
                    },
                )
                assert not duplicated.is_error, duplicated.content
                assert duplicated.structured_content is not None
                renamed = await session.call_tool(
                    "rename_pou", {
                        "project_path": str(tmp_path), "pou_name": "CopiedBlock", "new_name": "RenamedBlock",
                        "expected_content_hash": duplicated.structured_content["content_hash"],
                        "expected_absent": True,
                    },
                )
                assert not renamed.is_error, renamed.content
                assert renamed.structured_content is not None
                deleted = await session.call_tool(
                    "delete_pou", {
                        "project_path": str(tmp_path), "pou_name": "RenamedBlock",
                        "expected_content_hash": renamed.structured_content["content_hash"],
                    },
                )
                assert not deleted.is_error, deleted.content
                assert deleted.structured_content is not None
                assert deleted.structured_content["content_hash"] is None


    # Reaching here also requires both SDK contexts to finish their shutdown paths.
    assert pou.read_bytes() == replacement.encode("utf-8")


@pytest.mark.anyio
async def test_stdio_lifecycle_create_metadata_clone_export_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """External stdio client drives create → inspect → metadata → clone/export/import."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    # Official create path: a minimal fake openplc-cli that writes the same
    # on-disk shape the real CLI produces for a default project.
    fake_cli = bin_dir / ("openplc-cli.cmd" if os.name == "nt" else "openplc-cli")
    fake_src = r'''
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print(json.dumps({"ok": True, "version": "0.0.0-fake"}))
    raise SystemExit(0)
if args[:1] != ["create"]:
    print("unsupported", file=sys.stderr)
    raise SystemExit(2)
name = args[1]
path = Path(args[args.index("--path") + 1])
ptype = args[args.index("--type") + 1] if "--type" in args else "plc-project"
dest = path / name
dest.mkdir(parents=True, exist_ok="--force" in args)
(dest / "project.json").write_text(json.dumps({
    "meta": {"name": name, "type": ptype},
    "data": {
        "pous": [],
        "dataTypes": [],
        "libraries": [],
        "configuration": {"resource": {"tasks": [], "instances": [], "globalVariables": []}},
    },
}, indent=2) + "\n", encoding="utf-8")
(dest / "pous" / "programs").mkdir(parents=True, exist_ok=True)
(dest / "pous" / "programs" / "main.st").write_bytes(b"PROGRAM main\nEND_PROGRAM\n")
if ptype == "plc-library":
    (dest / "library.json").write_text(json.dumps({
        "name": name, "displayName": name, "version": "0.1.0",
        "namespace": name.lower(), "description": "",
    }, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"ok": True, "name": name, "type": ptype, "projectPath": str(dest)}))
'''
    if os.name == "nt":
        fake_cli.write_text(f'@"{sys.executable}" -c {json.dumps(fake_src)} %*\n', encoding="utf-8")
        # Simpler: write a python file and a cmd wrapper
        impl = bin_dir / "fake_cli.py"
        impl.write_text(fake_src, encoding="utf-8")
        fake_cli.write_text(f'@"{sys.executable}" "{impl}" %*\n', encoding="utf-8")
    else:
        fake_cli.write_text(f"#!{sys.executable}\n" + fake_src, encoding="utf-8")
        fake_cli.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["OPENPLC_MCP_WORKSPACE_ROOTS"] = str(workspace)

    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "openplc_engineering_mcp.server"],
        cwd=tmp_path,
        env=env,
    )

    with anyio.fail_after(45):
        async with stdio_client(server) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                names = {tool.name for tool in listed.tools}
                assert {
                    "create_project",
                    "update_project_metadata",
                    "clone_project",
                    "export_project",
                    "import_project",
                } <= names

                created = await session.call_tool(
                    "create_project",
                    {"name": "StdioLife", "path": str(workspace), "project_type": "plc-project"},
                )
                assert not created.is_error, created.content
                assert created.structured_content is not None
                project_path = created.structured_content["path"]
                assert Path(project_path).is_dir()

                validated = await session.call_tool("validate_project", {"project_path": project_path})
                assert not validated.is_error
                assert validated.structured_content is not None
                content_hash = validated.structured_content["content_hash"]
                assert content_hash.startswith("sha256:")

                overview = await session.call_tool(
                    "get_project_overview", {"project_path": project_path}
                )
                assert not overview.is_error
                assert overview.structured_content is not None
                assert overview.structured_content["name"] == "StdioLife"

                renamed = await session.call_tool(
                    "update_project_metadata",
                    {
                        "project_path": project_path,
                        "expected_content_hash": content_hash,
                        "name": "StdioLifeRenamed",
                    },
                )
                assert not renamed.is_error, renamed.content
                assert renamed.structured_content is not None
                assert renamed.structured_content["name"] == "StdioLifeRenamed"

                cloned = await session.call_tool(
                    "clone_project",
                    {"project_path": project_path, "path": str(workspace), "name": "StdioClone"},
                )
                assert not cloned.is_error, cloned.content
                clone_path = cloned.structured_content["path"]
                assert Path(clone_path).is_dir()

                archive = workspace / "life.zip"
                exported = await session.call_tool(
                    "export_project",
                    {"project_path": project_path, "archive_path": str(archive)},
                )
                assert not exported.is_error, exported.content
                assert archive.is_file()

                imported = await session.call_tool(
                    "import_project",
                    {
                        "archive_path": str(archive),
                        "path": str(workspace),
                        "name": "StdioImported",
                    },
                )
                assert not imported.is_error, imported.content
                imported_path = imported.structured_content["path"]
                assert Path(imported_path).is_dir()

                # Untrusted source paths are rejected over the external transport.
                outside = tmp_path / "outside"
                outside.mkdir()
                (outside / "project.json").write_bytes((Path(project_path) / "project.json").read_bytes())
                external_archive = outside / "external.zip"
                external_archive.write_bytes(archive.read_bytes())
                for tool, arguments in (
                    ("clone_project", {
                        "project_path": str(outside), "path": str(workspace), "name": "DeniedClone",
                    }),
                    ("export_project", {
                        "project_path": str(outside), "archive_path": str(workspace / "denied.zip"),
                    }),
                    ("import_project", {
                        "archive_path": str(external_archive), "path": str(workspace), "name": "DeniedImport",
                    }),
                ):
                    denied = await session.call_tool(tool, arguments)
                    assert denied.is_error, denied.content
                    assert "authorized workspace root" in str(denied.content)

                # Independent engineering content: same POU bytes in clone and import.
                for other in (clone_path, imported_path):
                    other_pou = Path(other) / "pous" / "programs" / "main.st"
                    assert other_pou.read_bytes() == (
                        Path(project_path) / "pous" / "programs" / "main.st"
                    ).read_bytes()


@pytest.mark.anyio
async def test_stdio_recovery_guard_survives_server_restart(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps({"meta": {"name": "Test", "type": "plc-project"}}), encoding="utf-8",
    )
    marker = project / ".openplc-mcp-recovery.json"
    marker.write_text("interrupted transaction", encoding="utf-8")
    env = dict(os.environ)
    env["OPENPLC_MCP_WORKSPACE_ROOTS"] = str(tmp_path)
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "openplc_engineering_mcp.server"],
        cwd=tmp_path,
        env=env,
    )
    # Two distinct server processes see the persistent guard. No CLI is needed
    # because compilation must be denied before resolving the executable.
    with anyio.fail_after(45):
        for _ in range(2):
            async with (
                stdio_client(server) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                validation = await session.call_tool("validate_project", {"project_path": str(project)})
                assert not validation.is_error
                assert validation.structured_content is not None
                assert "recovery required" in validation.structured_content["warnings"][0]
                denied = await session.call_tool("compile_project", {"project_path": str(project)})
                assert denied.is_error, denied.content
                assert "recovery required" in str(denied.content)
                denied = await session.call_tool("clone_project", {
                    "project_path": str(project), "path": str(tmp_path), "name": "Denied",
                })
                assert denied.is_error, denied.content
                assert "recovery required" in str(denied.content)
    assert marker.exists()
    assert not (tmp_path / "Denied").exists()


def _fake_cli_pids(pids_file: Path) -> list[int]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if pids_file.exists():
            return [int(line) for line in pids_file.read_text(encoding="utf-8").split() if line]
        time.sleep(0.1)
    raise AssertionError("fake openplc-cli never reported its process ids")


class _RawStdioSession:
    """Drive one server process with raw JSON-RPC lines and a background reader."""

    def __init__(self, command: list[str], env: dict[str, str], cwd: Path) -> None:
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=str(cwd),
        )
        self.lines: queue.Queue[str] = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        stdout = self.process.stdout
        assert stdout is not None
        for line in stdout:
            self.lines.put(line)
        stdout.close()

    def send(self, message: dict) -> None:
        stdin = self.process.stdin
        assert stdin is not None
        stdin.write(json.dumps(message) + "\n")
        stdin.flush()

    def next_message(self, timeout: float) -> dict | None:
        try:
            return json.loads(self.lines.get(timeout=timeout))
        except queue.Empty:
            return None

    def initialize(self) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "lifecycle-probe", "version": "0"},
                },
            }
        )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            message = self.next_message(1)
            if message is not None and message.get("id") == 1:
                break
        else:
            raise AssertionError("server never answered initialize")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def close_stdin_and_wait(self, timeout: float) -> float:
        started = time.monotonic()
        assert self.process.stdin is not None
        self.process.stdin.close()
        self.process.wait(timeout=timeout)
        if self.process.stderr is not None:
            self.process.stderr.close()
        return time.monotonic() - started


def _server_env(fake_openplc_cli, timeout_seconds: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(fake_openplc_cli.bin_dir), env.get("PATH", "")])
    env["OPENPLC_MCP_COMPILE_TIMEOUT_SECONDS"] = timeout_seconds
    return env


def test_stdio_cancellation_terminates_in_flight_compilation(
    tmp_path: Path, fake_openplc_cli
) -> None:
    """A real notifications/cancelled stops the compile tree promptly.

    The compile timeout is 120 seconds, so the CLI tree dying (and the session
    staying usable) can only be explained by the cancellation path, never by
    waiting out the timeout. The project path also carries a space and accented
    characters through the whole boundary.
    """
    project = tmp_path / "projeto ação"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps({"meta": {"name": "Stdio cancel", "type": "plc-project"}}), encoding="utf-8"
    )
    session = _RawStdioSession(
        [sys.executable, "-m", "openplc_engineering_mcp.server"],
        _server_env(fake_openplc_cli, "120"),
        tmp_path,
    )
    try:
        session.initialize()
        session.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "compile_project", "arguments": {"project_path": str(project)}},
            }
        )
        pids = _fake_cli_pids(fake_openplc_cli.pids_file)

        # Cancel the in-flight request and give the server time to answer wrongly.
        session.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            message = session.next_message(1)
            assert message is None or message.get("id") != 2, "cancelled request was answered"

        # The abandoned CLI tree dies within the interruption bound, not the timeout.
        wait_for_process_exit(pids, timeout=30)

        # The same connection keeps serving unrelated tools afterwards.
        session.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "validate_project", "arguments": {"project_path": str(project)}},
            }
        )
        recovered = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            recovered = session.next_message(1)
            if recovered is not None and recovered.get("id") == 3:
                break
        assert recovered is not None and recovered.get("id") == 3
        assert not recovered["result"]["isError"]
    finally:
        elapsed = session.close_stdin_and_wait(timeout=30)
        assert elapsed < 30, f"server shutdown took {elapsed:.1f}s"


def test_stdio_disconnect_terminates_in_flight_compilation(
    tmp_path: Path, fake_openplc_cli
) -> None:
    """A client vanishing mid-compilation still gets a bounded, descendant-free shutdown.

    With a 120-second compile timeout, a prompt exit proves the disconnect path
    terminates the compilation instead of waiting for the timeout to fire.
    """
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps({"meta": {"name": "Stdio disconnect", "type": "plc-project"}}), encoding="utf-8"
    )
    session = _RawStdioSession(
        [sys.executable, "-m", "openplc_engineering_mcp.server"],
        _server_env(fake_openplc_cli, "120"),
        project,
    )
    session.initialize()
    session.send(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "compile_project", "arguments": {"project_path": str(project)}},
        }
    )
    pids = _fake_cli_pids(fake_openplc_cli.pids_file)

    # The client disappears while the compilation is still running.
    elapsed = session.close_stdin_and_wait(timeout=45)
    assert elapsed < 45, f"server waited {elapsed:.1f}s after disconnect; timeout is 120s"

    wait_for_process_exit(pids)


def _gated_server_env(gated_openplc_cli) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(gated_openplc_cli.bin_dir), env.get("PATH", "")])
    env["OPENPLC_MCP_COMPILE_TIMEOUT_SECONDS"] = "120"
    return env


def _await_response(session: _RawStdioSession, request_id: int, timeout: float = 15) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = session.next_message(1)
        if message is not None and message.get("id") == request_id:
            return message
    raise AssertionError(f"server never answered request {request_id}")


def _invocation_count(invocations_file: Path) -> int:
    if not invocations_file.exists():
        return 0
    return len([line for line in invocations_file.read_text(encoding="utf-8").split() if line])


def test_stdio_cancelled_lock_wait_never_compiles_and_serialization_holds(
    tmp_path: Path, gated_openplc_cli
) -> None:
    """A notifications/cancelled for a request still waiting for the project lock.

    The first compilation holds the project lock inside the gated CLI, so the
    second request can only be waiting for it. Cancelling that request must end
    the wait without answering it and without ever spawning a second CLI, while
    the first compilation completes undisturbed and keeps diagnostics ownership.
    """
    project = tmp_path / "projeto"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps({"meta": {"name": "Stdio wait cancel", "type": "plc-project"}}), encoding="utf-8"
    )
    session = _RawStdioSession(
        [sys.executable, "-m", "openplc_engineering_mcp.server"],
        _gated_server_env(gated_openplc_cli),
        tmp_path,
    )
    try:
        session.initialize()
        session.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "compile_project", "arguments": {"project_path": str(project)}},
            }
        )
        wait_for_cli_invocations(gated_openplc_cli.invocations_file, count=1)

        # A second compilation of the same project can only be waiting for the lock.
        session.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "compile_project", "arguments": {"project_path": str(project)}},
            }
        )
        time.sleep(0.5)
        session.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3}}
        )
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            message = session.next_message(1)
            assert message is None or message.get("id") != 3, "cancelled waiting request was answered"

        # The cancelled request never spawned its own CLI; the first compile finishes.
        gated_openplc_cli.release_file.touch()
        finished = _await_response(session, 2)
        assert not finished["result"]["isError"]
        assert finished["result"]["structuredContent"] == {
            "success": True,
            "exit_code": 0,
            "output": {"ok": True},
        }
        assert _invocation_count(gated_openplc_cli.invocations_file) == 1

        session.send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_diagnostics", "arguments": {"project_path": str(project)}},
            }
        )
        diagnostics = _await_response(session, 4)
        assert not diagnostics["result"]["isError"]
        assert diagnostics["result"]["structuredContent"] == {
            "result": ["main.st:1: error: gated compile diagnostic"]
        }
    finally:
        elapsed = session.close_stdin_and_wait(timeout=30)
        assert elapsed < 30, f"server shutdown took {elapsed:.1f}s"

    # Diagnostics are process-local: a restarted server starts with none stored.
    restarted = _RawStdioSession(
        [sys.executable, "-m", "openplc_engineering_mcp.server"],
        _gated_server_env(gated_openplc_cli),
        tmp_path,
    )
    try:
        restarted.initialize()
        restarted.send(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "get_diagnostics", "arguments": {"project_path": str(project)}},
            }
        )
        answer = _await_response(restarted, 9)
        assert answer["result"]["isError"]
    finally:
        restarted.close_stdin_and_wait(timeout=30)
