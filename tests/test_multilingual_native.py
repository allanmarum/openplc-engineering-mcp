"""Native multilingual fixture and compiler qualification when openplc-cli is available.

These tests create POUs for every MCP-supported persistence language and, when
the pinned CLI is on PATH, compile representative legal combinations against
the validation target. Runtime behavioral qualification remains
NOT_YET_QUALIFIED for this offline feature.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from openplc_engineering_mcp.openplc.compiler import compile_project
from openplc_engineering_mcp.openplc.languages import get_supported_languages
from openplc_engineering_mcp.openplc.pous import list_pous, read_pou
from openplc_engineering_mcp.openplc.project import validate_project

pytestmark = pytest.mark.skipif(
    shutil.which("openplc-cli") is None,
    reason="openplc-cli not available on PATH for native multilingual evidence",
)

_VALIDATION_PINS = Path(__file__).resolve().parents[1] / "environment" / "validation.json"

# Legal language/POU-kind combinations for the representative Runtime v4 target.
# SFC is intentionally excluded: native persistence and compilation are unsupported.
_PERSISTENCE_LANGUAGES = {
    "st": [".st"],
    "il": [".il"],
    "ld": [".ld"],
    "fbd": [".fbd"],
    "python": [".py"],
    "cpp": [".cpp"],
}


def _validation_target() -> str:
    pins = json.loads(_VALIDATION_PINS.read_text(encoding="utf-8"))
    target = pins["openplc"]["target"]
    assert isinstance(target, str) and target
    return target


def _minimal_project(root: Path) -> Path:
    project = root / "Multilingual"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps({"meta": {"name": "Multilingual", "type": "plc-project"}}),
        encoding="utf-8",
    )
    for directory in (
        "pous/programs",
        "pous/functions",
        "pous/function-blocks",
        "datatypes",
        "devices",
    ):
        (project / directory).mkdir(parents=True, exist_ok=True)
    (project / "devices" / "configuration.json").write_text(
        json.dumps({"deviceBoard": _validation_target()}, indent=2) + "\n",
        encoding="utf-8",
    )
    (project / "devices" / "pin-mapping.json").write_text(
        json.dumps({}, indent=2) + "\n", encoding="utf-8",
    )
    return project


def _write_pou(project: Path, pou_type: str, name: str, language: str) -> Path:
    folder = {
        "program": "programs",
        "function": "functions",
        "function-block": "function-blocks",
    }[pou_type]
    extension = _PERSISTENCE_LANGUAGES[language][0]
    path = project / "pous" / folder / f"{name}{extension}"

    if language == "st":
        if pou_type == "function":
            body = (
                f"FUNCTION {name} : INT\n"
                "VAR_INPUT\n    value : INT;\nEND_VAR\n"
                f"    {name} := value;\n"
                "END_FUNCTION\n"
            )
        elif pou_type == "function-block":
            body = (
                f"FUNCTION_BLOCK {name}\n"
                "VAR_INPUT\n    enable : BOOL;\nEND_VAR\n"
                "VAR_OUTPUT\n    done : BOOL;\nEND_VAR\n"
                "    done := enable;\n"
                "END_FUNCTION_BLOCK\n"
            )
        else:
            body = (
                f"PROGRAM {name}\n"
                "VAR\n    counter : INT := 0;\nEND_VAR\n"
                "    counter := counter + 1;\n"
                "END_PROGRAM\n"
            )
    elif language == "il":
        if pou_type == "function":
            body = (
                f"FUNCTION {name} : INT\n"
                "VAR_INPUT\n    value : INT;\nEND_VAR\n"
                f"    {name} := value;\n"
                "END_FUNCTION\n"
            )
        elif pou_type == "function-block":
            body = (
                f"FUNCTION_BLOCK {name}\n"
                "VAR_INPUT\n    enable : BOOL;\nEND_VAR\n"
                "VAR_OUTPUT\n    done : BOOL;\nEND_VAR\n"
                "    LD enable\n"
                "    ST done\n"
                "END_FUNCTION_BLOCK\n"
            )
        else:
            body = (
                f"PROGRAM {name}\n"
                "VAR\n    counter : INT := 0;\nEND_VAR\n"
                "    LD counter\n"
                "    ADD 1\n"
                "    ST counter\n"
                "END_PROGRAM\n"
            )
    elif language == "ld":
        graph = {
            "name": name,
            "rungs": [
                {
                    "id": "rung-1",
                    "comment": "",
                    "nodes": [
                        {
                            "id": "left-rail",
                            "type": "powerRail",
                            "position": {"x": 0, "y": 0},
                            "data": {
                                "variant": "left",
                                "handles": [
                                    {"id": "left-rail", "position": "right", "type": "source"}
                                ],
                            },
                        },
                        {
                            "id": "CONTACT_1",
                            "type": "contact",
                            "position": {"x": 20, "y": 0},
                            "data": {
                                "variant": "default",
                                "variable": {"name": "enable"},
                                "handles": [
                                    {"id": "input", "position": "left", "type": "target"},
                                    {"id": "output", "position": "right", "type": "source"},
                                ],
                            },
                        },
                        {
                            "id": "COIL_1",
                            "type": "coil",
                            "position": {"x": 60, "y": 0},
                            "data": {
                                "variant": "default",
                                "variable": {"name": "done"},
                                "handles": [
                                    {"id": "input", "position": "left", "type": "target"},
                                    {"id": "output", "position": "right", "type": "source"},
                                ],
                            },
                        },
                        {
                            "id": "right-rail",
                            "type": "powerRail",
                            "position": {"x": 100, "y": 0},
                            "data": {
                                "variant": "right",
                                "handles": [
                                    {"id": "right-rail", "position": "left", "type": "target"}
                                ],
                            },
                        },
                    ],
                    "edges": [
                        {
                            "id": "e1",
                            "source": "left-rail",
                            "sourceHandle": "left-rail",
                            "target": "CONTACT_1",
                            "targetHandle": "input",
                        },
                        {
                            "id": "e2",
                            "source": "CONTACT_1",
                            "sourceHandle": "output",
                            "target": "COIL_1",
                            "targetHandle": "input",
                        },
                        {
                            "id": "e3",
                            "source": "COIL_1",
                            "sourceHandle": "output",
                            "target": "right-rail",
                            "targetHandle": "right-rail",
                        },
                    ],
                }
            ],
        }
        keyword = {
            "program": f"PROGRAM {name}",
            "function": f"FUNCTION {name} : BOOL",
            "function-block": f"FUNCTION_BLOCK {name}",
        }[pou_type]
        end = {
            "program": "END_PROGRAM",
            "function": "END_FUNCTION",
            "function-block": "END_FUNCTION_BLOCK",
        }[pou_type]
        if pou_type == "function":
            var_block = "VAR_INPUT\n    enable : BOOL;\nEND_VAR\nVAR_OUTPUT\n    done : BOOL;\nEND_VAR\n"
        else:
            var_block = "VAR\n    enable : BOOL;\n    done : BOOL;\nEND_VAR\n"
        body = keyword + "\n" + var_block + "\n" + json.dumps(graph, indent=2) + "\n" + end + "\n"
    elif language == "fbd":
        graph = {
            "name": name,
            "rung": {
                "comment": "",
                "nodes": [
                    {
                        "id": "INPUT_1",
                        "type": "input-variable",
                        "position": {"x": 0, "y": 0},
                        "data": {
                            "variant": "input-variable",
                            "variable": {"name": "enable"},
                            "handles": [
                                {
                                    "id": "output-variable",
                                    "position": "right",
                                    "type": "source",
                                }
                            ],
                        },
                    },
                    {
                        "id": "OUTPUT_1",
                        "type": "output-variable",
                        "position": {"x": 80, "y": 0},
                        "data": {
                            "variant": "output-variable",
                            "variable": {"name": "done"},
                            "handles": [
                                {
                                    "id": "input-variable",
                                    "position": "left",
                                    "type": "target",
                                }
                            ],
                        },
                    },
                ],
                "edges": [
                    {
                        "id": "e1",
                        "source": "INPUT_1",
                        "sourceHandle": "output-variable",
                        "target": "OUTPUT_1",
                        "targetHandle": "input-variable",
                    }
                ],
            },
        }
        keyword = {
            "program": f"PROGRAM {name}",
            "function": f"FUNCTION {name} : BOOL",
            "function-block": f"FUNCTION_BLOCK {name}",
        }[pou_type]
        end = {
            "program": "END_PROGRAM",
            "function": "END_FUNCTION",
            "function-block": "END_FUNCTION_BLOCK",
        }[pou_type]
        if pou_type == "function":
            var_block = "VAR_INPUT\n    enable : BOOL;\nEND_VAR\nVAR_OUTPUT\n    done : BOOL;\nEND_VAR\n"
        else:
            var_block = "VAR\n    enable : BOOL;\n    done : BOOL;\nEND_VAR\n"
        body = keyword + "\n" + var_block + "\n" + json.dumps(graph, indent=2) + "\n" + end + "\n"
    elif language == "python":
        # Hybrid FB: IEC wrapper + Python body. Valid for inspection; compile on Runtime v4
        # may still reject interface shapes — tests assert inspection first, compile second.
        body = (
            f"FUNCTION_BLOCK {name}\n"
            "VAR_INPUT\n    enable : BOOL;\nEND_VAR\n"
            "VAR_OUTPUT\n    done : BOOL;\nEND_VAR\n"
            "def block_loop():\n"
            "    return None\n"
            "END_FUNCTION_BLOCK\n"
        )
    elif language == "cpp":
        body = (
            f"FUNCTION_BLOCK {name}\n"
            "VAR_INPUT\n    enable : BOOL;\nEND_VAR\n"
            "VAR_OUTPUT\n    done : BOOL;\nEND_VAR\n"
            "void setup() {}\n"
            "void loop() {}\n"
            "END_FUNCTION_BLOCK\n"
        )
    else:  # pragma: no cover - language matrix is fixed above
        raise AssertionError(language)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body.encode("utf-8"))
    return path


def test_language_matrix_marks_sfc_unsupported() -> None:
    result = get_supported_languages()
    sfc = next(item for item in result["languages"] if item["id"] == "sfc")
    assert sfc["file_extensions"] == []
    assert sfc["mcp_inspection"] == "unsupported"
    assert sfc["native_compilation"] == "unsupported"


def test_inspect_every_persistence_language(tmp_path: Path) -> None:
    project = _minimal_project(tmp_path)
    # Programs for IEC languages; FBs for python/cpp.
    for language in ("st", "il", "ld", "fbd"):
        _write_pou(project, "program", f"Prog_{language}", language)
    for language in ("python", "cpp"):
        _write_pou(project, "function-block", f"Fb_{language}", language)
    _write_pou(project, "function", "Fn_st", "st")

    pous = list_pous(str(project))
    by_name = {pou["name"]: pou for pou in pous}
    assert set(by_name) == {
        "Prog_st",
        "Prog_il",
        "Prog_ld",
        "Prog_fbd",
        "Fn_st",
        "Fb_python",
        "Fb_cpp",
    }
    assert by_name["Prog_ld"]["body_kind"] == "graphical"
    assert by_name["Prog_fbd"]["body_kind"] == "graphical"
    assert by_name["Fb_python"]["body_kind"] == "hybrid"
    assert by_name["Fb_cpp"]["body_kind"] == "hybrid"
    assert by_name["Prog_st"]["body_kind"] == "textual"
    assert by_name["Fn_st"]["return_type"] == "INT"

    # Read operations leave exact bytes unchanged.
    snapshots = {}
    for name in by_name:
        before = read_pou(str(project), name)
        snapshots[name] = (before["content"], before["content_hash"])
        after = read_pou(str(project), name)
        assert after["content"] == before["content"]
        assert after["content_hash"] == before["content_hash"]
    for name, (content, _) in snapshots.items():
        path = project / by_name[name]["path"]
        assert path.read_bytes() == content.encode("utf-8")

    assert validate_project(str(project))["valid"] is True


@pytest.mark.parametrize(
    ("pou_type", "language"),
    [
        ("program", "st"),
        ("function", "st"),
        ("function-block", "st"),
        ("program", "il"),
        ("function", "il"),
        ("function-block", "il"),
        ("program", "ld"),
        ("function", "ld"),
        ("function-block", "ld"),
        ("program", "fbd"),
        ("function", "fbd"),
        ("function-block", "fbd"),
    ],
)
def test_native_compile_iec_language_matrix(
    tmp_path: Path, pou_type: str, language: str
) -> None:
    project = _minimal_project(tmp_path)
    name = f"Native_{language}_{pou_type.replace('-', '')}"
    _write_pou(project, pou_type, name, language)
    # Provide a tiny ST program entry point so the project has a main task target.
    if not (project / "pous" / "programs" / "MAIN.st").exists():
        (project / "pous" / "programs" / "MAIN.st").write_text(
            "PROGRAM MAIN\nVAR\n    x : INT := 0;\nEND_VAR\n    x := x + 1;\nEND_PROGRAM\n",
            encoding="utf-8",
        )
    # Point default instance at MAIN if present in project.json — create minimal config.
    metadata = json.loads((project / "project.json").read_text(encoding="utf-8"))
    metadata.setdefault("data", {})
    metadata["data"]["configuration"] = {
        "resource": {
            "tasks": [
                {
                    "name": "task0",
                    "triggering": "Cyclic",
                    "interval": "T#20ms",
                    "priority": 1,
                }
            ],
            "instances": [{"name": "instance0", "task": "task0", "program": "MAIN"}],
            "globalVariables": [],
        }
    }
    (project / "project.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    result = compile_project(str(project))
    # Success is expected for simple legal IEC combinations on Runtime v4.
    # If the native compiler rejects a shape, surface as failure rather than skip.
    assert result["success"] is True, result


def test_native_compile_st_function_and_fb(tmp_path: Path) -> None:
    project = _minimal_project(tmp_path)
    _write_pou(project, "function", "AddOne", "st")
    _write_pou(project, "function-block", "Blink", "st")
    (project / "pous" / "programs" / "MAIN.st").write_text(
        "PROGRAM MAIN\n"
        "VAR\n"
        "    n : INT := 0;\n"
        "    b : Blink;\n"
        "END_VAR\n"
        "    n := AddOne(n);\n"
        "    b(enable := TRUE);\n"
        "END_PROGRAM\n",
        encoding="utf-8",
    )
    metadata = json.loads((project / "project.json").read_text(encoding="utf-8"))
    metadata.setdefault("data", {})
    metadata["data"]["configuration"] = {
        "resource": {
            "tasks": [
                {"name": "task0", "triggering": "Cyclic", "interval": "T#20ms", "priority": 1}
            ],
            "instances": [{"name": "instance0", "task": "task0", "program": "MAIN"}],
            "globalVariables": [],
        }
    }
    (project / "project.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    result = compile_project(str(project))
    assert result["success"] is True, result
