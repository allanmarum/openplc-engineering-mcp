"""Opt-in local simulator qualification, without live controller access."""

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from openplc_engineering_mcp.openplc.lifecycle import create_project


@pytest.mark.skipif(
    os.environ.get("OPENPLC_MCP_QUALIFY_SIMULATOR") != "1" or shutil.which("openplc-cli") is None,
    reason="requires explicitly enabled local simulator qualification and native CLI",
)
def test_native_simulator_start_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    project = create_project("NativeSimulation", str(tmp_path), language="st")["path"]
    user = tmp_path / "userdata"
    for folder in ("User/History", "User/Runtime", "arduino/data"):
        (user / folder).mkdir(parents=True)
    for filename in (
        "User/History/projects.json", "User/History/libraries.json",
        "User/Runtime/arduino-core-control.json", "User/Runtime/arduino-library-control.json",
    ):
        (user / filename).write_text("[]")
    log = tmp_path / "simulator.log"
    started = False
    with log.open("wb") as stream:
        process = subprocess.Popen(
            ["openplc-cli", "simulate", project, "--user-data", str(user), "--json"],
            stdout=stream, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 75
            while process.poll() is None and time.monotonic() < deadline:
                if "Press Ctrl+C to stop" in log.read_text(errors="replace"):
                    started = True
                    process.send_signal(signal.SIGINT)
                    break
                time.sleep(0.5)
            if process.poll() is None and not started:
                process.send_signal(signal.SIGINT)
            process.wait(timeout=10)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
    output = log.read_text(errors="replace")
    assert started, output
    assert process.returncode == 0, output
    result = json.loads(output.strip().splitlines()[-1])
    assert result["ok"] is True
    assert result["target"] == "OpenPLC Simulator"
    assert result["ranMs"] > 0
