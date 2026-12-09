"""MCP tool registration and stdio server entry point."""

from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from openplc_engineering_mcp.openplc.compiler import CompileResult
from openplc_engineering_mcp.openplc.compiler import compile_project_async as compile_openplc_project
from openplc_engineering_mcp.openplc.compiler import get_diagnostics as read_compile_diagnostics
from openplc_engineering_mcp.openplc.datatypes import DataTypeInfo
from openplc_engineering_mcp.openplc.datatypes import list_datatypes as inspect_datatypes
from openplc_engineering_mcp.openplc.execution import ExecutionConfiguration
from openplc_engineering_mcp.openplc.execution import (
    get_execution_configuration as inspect_execution_configuration,
)
from openplc_engineering_mcp.openplc.io import IOConfiguration
from openplc_engineering_mcp.openplc.io import get_io_configuration as inspect_io_configuration
from openplc_engineering_mcp.openplc.languages import (
    SupportedLanguagesResult,
)
from openplc_engineering_mcp.openplc.languages import (
    get_supported_languages as inspect_supported_languages,
)
from openplc_engineering_mcp.openplc.lifecycle import (
    CloneProjectResult,
    CreateProjectResult,
    ExportProjectResult,
    ImportProjectResult,
    UpdateProjectMetadataResult,
)
from openplc_engineering_mcp.openplc.lifecycle import clone_project as clone_openplc_project
from openplc_engineering_mcp.openplc.lifecycle import create_project as create_openplc_project
from openplc_engineering_mcp.openplc.lifecycle import export_project as export_openplc_project
from openplc_engineering_mcp.openplc.lifecycle import import_project as import_openplc_project
from openplc_engineering_mcp.openplc.lifecycle import (
    update_project_metadata as update_openplc_project_metadata,
)
from openplc_engineering_mcp.openplc.overview import ProjectOverview
from openplc_engineering_mcp.openplc.overview import get_project_overview as inspect_project_overview
from openplc_engineering_mcp.openplc.pou_lifecycle import PouMutationResult
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou as create_pou_source
from openplc_engineering_mcp.openplc.pou_lifecycle import delete_pou as delete_pou_source
from openplc_engineering_mcp.openplc.pou_lifecycle import duplicate_pou as duplicate_pou_source
from openplc_engineering_mcp.openplc.pou_lifecycle import rename_pou as rename_pou_source
from openplc_engineering_mcp.openplc.pous import PouContent, PouInfo, PouType, UpdatePouResult
from openplc_engineering_mcp.openplc.pous import list_pous as inspect_pous
from openplc_engineering_mcp.openplc.pous import read_pou as inspect_pou
from openplc_engineering_mcp.openplc.pous import update_pou as update_pou_source
from openplc_engineering_mcp.openplc.project import ProjectStructure, ProjectValidation
from openplc_engineering_mcp.openplc.project import get_project_structure as inspect_project_structure
from openplc_engineering_mcp.openplc.project import validate_project as inspect_project
from openplc_engineering_mcp.openplc.references import (
    FindReferencesResult,
    GetDependenciesResult,
    SearchSymbolsResult,
)
from openplc_engineering_mcp.openplc.references import (
    find_references as inspect_find_references,
)
from openplc_engineering_mcp.openplc.references import (
    get_dependencies as inspect_get_dependencies,
)
from openplc_engineering_mcp.openplc.references import (
    search_symbols as inspect_search_symbols,
)
from openplc_engineering_mcp.openplc.symbols import ListSymbolsResult
from openplc_engineering_mcp.openplc.symbols import list_symbols as inspect_list_symbols
from openplc_engineering_mcp.openplc.variables import VariableInfo
from openplc_engineering_mcp.openplc.variables import list_global_variables as inspect_global_variables
from openplc_engineering_mcp.openplc.variables import list_variables as inspect_variables

mcp = MCPServer("openplc-engineering")
_READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_LOCAL_WRITE = ToolAnnotations(read_only_hint=False, open_world_hint=False)


@mcp.tool(annotations=_READ_ONLY)
def get_project_overview(project_path: str, native_model: bool = False) -> ProjectOverview:
    """Return engineering navigation; native_model=True loads a strict Editor-model snapshot."""
    return inspect_project_overview(project_path, native_model=native_model)


@mcp.tool(annotations=_READ_ONLY)
def get_project_structure(project_path: str) -> ProjectStructure:
    """Return the relevant file structure of an OpenPLC Editor project."""
    return inspect_project_structure(project_path)


@mcp.tool(annotations=_READ_ONLY)
def get_supported_languages() -> SupportedLanguagesResult:
    """Discover OpenPLC languages, POU kinds, capabilities, and graphical vocabulary.

    Reports native recognition/loading/saving/editing/compilation/runtime and
    MCP inspection/mutation support for ST, IL, LD, FBD, Python, C++, and SFC,
    plus LD/FBD engineering node and connection vocabulary. Runtime behavioral
    qualification is NOT_YET_QUALIFIED.
    """
    return inspect_supported_languages()


@mcp.tool(annotations=_READ_ONLY)
def list_pous(project_path: str) -> list[PouInfo]:
    """List the programs, function blocks, and functions in an OpenPLC project."""
    return inspect_pous(project_path)


@mcp.tool(annotations=_READ_ONLY)
def list_datatypes(project_path: str) -> list[DataTypeInfo]:
    """List the project-defined data types of an OpenPLC project."""
    return inspect_datatypes(project_path)


@mcp.tool(annotations=_READ_ONLY)
def get_execution_configuration(project_path: str) -> ExecutionConfiguration:
    """Return the execution tasks and program instances of an OpenPLC project."""
    return inspect_execution_configuration(project_path)


@mcp.tool(annotations=_READ_ONLY)
def get_io_configuration(project_path: str) -> IOConfiguration:
    """Return the selected device board and its active physical I/O mapping."""
    return inspect_io_configuration(project_path)


@mcp.tool(annotations=_READ_ONLY)
def read_pou(project_path: str, pou_name: str) -> PouContent:
    """Read a POU from an OpenPLC project by name with structured body inspection."""
    return inspect_pou(project_path, pou_name)


@mcp.tool(annotations=_LOCAL_WRITE)
def create_pou(
    project_path: str,
    pou_name: str,
    pou_type: PouType,
    language: str,
    expected_absent: bool,
    declarations_text: str = "",
    body_text: str | None = None,
    return_type: str | None = None,
    documentation: str = "",
    graph_spec: dict[str, Any] | None = None,
) -> UpdatePouResult:
    """Create a native POU without overwriting an existing engineering identity.

    Requires expected_absent=true, an authorized workspace root, and a
    configured native library pool. Python
    and C++ support Function Blocks only. LD/FBD accept empty bodies or a
    graph_spec describing serial ladder rungs or acyclic FBD connections. Raw
    graphical JSON is rejected. See get_supported_languages and docs/tools.md. Compile separately.
    """
    return create_pou_source(
        project_path, pou_name, pou_type, language, expected_absent,
        declarations_text, body_text, return_type, documentation, graph_spec,
    )


@mcp.tool(annotations=_LOCAL_WRITE)
def update_pou(
    project_path: str,
    pou_name: str,
    expected_content_hash: str,
    content: str | None = None,
    declarations_text: str | None = None,
    body_text: str | None = None,
    documentation: str | None = None,
    return_type: str | None = None,
    graph_spec: dict[str, Any] | None = None,
) -> UpdatePouResult:
    """Edit a POU using its exact-byte revision and authorized workspace.

    Supply domain fields to edit only those fields, or content for complete
    ST replacement. Textual and hybrid bodies are project data and are not
    executed. Graphical documentation can be edited; graph_spec replaces the whole supported
    graphical body and may include new declarations_text. Compile separately.
    """
    return update_pou_source(
        project_path, pou_name, content, expected_content_hash,
        declarations_text=declarations_text, body_text=body_text,
        documentation=documentation, return_type=return_type, graph_spec=graph_spec,
    )


@mcp.tool(annotations=_LOCAL_WRITE)
def duplicate_pou(
    project_path: str, pou_name: str, new_name: str, expected_content_hash: str, expected_absent: bool,
) -> PouMutationResult:
    """Duplicate a POU with a new declaration identity and exact source revision.

    Requires absence and the trusted library pool. External references stay
    unchanged. Unsupported self references are refused; hybrid bodies are
    copied verbatim rather than translated.
    """
    return duplicate_pou_source(project_path, pou_name, new_name, expected_content_hash, expected_absent)


@mcp.tool(annotations=_LOCAL_WRITE)
def rename_pou(
    project_path: str, pou_name: str, new_name: str, expected_content_hash: str, expected_absent: bool,
    expected_reference_hashes: dict[str, str] | None = None,
) -> PouMutationResult:
    """Rename a POU and proven static references, or refuse an incomplete impact scan.

    A blocked precondition reports the exact hashes of affected reference
    files. Supply those hashes in expected_reference_hashes to confirm the
    inspected revision. Unclassified graphical, metadata or dynamic native
    references block the operation. Publication is staged and recoverable,
    not a cross-process atomic transaction.
    """
    return rename_pou_source(
        project_path, pou_name, new_name, expected_content_hash, expected_absent, expected_reference_hashes,
    )


@mcp.tool(annotations=_LOCAL_WRITE)
def delete_pou(project_path: str, pou_name: str, expected_content_hash: str) -> PouMutationResult:
    """Delete an unreferenced POU with an exact revision and complete relevant static scan.

    Refuses references, ambiguous identities, or opaque dynamic source that
    prevents proving absence. Does not cascade or force deletion.
    """
    return delete_pou_source(project_path, pou_name, expected_content_hash)


@mcp.tool(annotations=_READ_ONLY)
def list_variables(project_path: str, pou_name: str) -> list[VariableInfo]:
    """List variables declared by a POU in an OpenPLC project."""
    return inspect_variables(project_path, pou_name)


@mcp.tool(annotations=_READ_ONLY)
def list_global_variables(project_path: str) -> list[VariableInfo]:
    """List the resource-level global variables configured in an OpenPLC project.

    This returns only configuration.resource.globalVariables; POU VAR_GLOBAL
    declarations and named global variable lists (GVLs) are separate concepts
    outside this tool. Use list_symbols for GVL discovery.
    """
    return inspect_global_variables(project_path)


@mcp.tool(annotations=_READ_ONLY)
def list_symbols(project_path: str, kinds: list[str] | None = None) -> ListSymbolsResult:
    """Discover engineering symbols: types, GVLs, globals, builtins, libraries, tasks, I/O, POUs."""
    return inspect_list_symbols(project_path, kinds=kinds)


@mcp.tool(annotations=_READ_ONLY)
def find_references(
    project_path: str,
    symbol_name: str,
    symbol_kind: str | None = None,
    direction: str = "incoming",
    pou_name: str | None = None,
    native_evidence: bool = False,
) -> FindReferencesResult:
    """Find incoming or outgoing references to a project symbol with resolution status.

    direction=incoming lists sites that mention the symbol (optionally excluding
    pou_name). direction=outgoing lists sites inside pou_name that mention the
    symbol. direction=both lists each site once across the project. line/column
    are 1-based against read_pou body_text. Uncertainty is scoped to the queried
    symbol; POU.Variable selects an explicitly scoped local declaration.
    Python/C++ dynamic references are unsupported rather than proven.
    native_evidence=True adds whole-project Editor search, structural impacts and
    ST-only compiler analysis evidence without promoting candidates to proven bindings.
    """
    return inspect_find_references(
        project_path,
        symbol_name,
        symbol_kind=symbol_kind,
        direction=direction,
        pou_name=pou_name,
        native_evidence=native_evidence,
    )


@mcp.tool(annotations=_READ_ONLY)
def get_dependencies(project_path: str, pou_name: str) -> GetDependenciesResult:
    """Return outgoing and incoming project-level dependencies for one POU.

    Qualified and candidate project-symbol relationships are distinguished by
    site resolution. Python/C++ lexical occurrences are excluded.
    """
    return inspect_get_dependencies(project_path, pou_name)


@mcp.tool(annotations=_READ_ONLY)
def search_symbols(
    project_path: str,
    query: str,
    kinds: list[str] | None = None,
    case_sensitive: bool = False,
) -> SearchSymbolsResult:
    """Search project engineering symbols by name or qualified name."""
    return inspect_search_symbols(project_path, query, kinds=kinds, case_sensitive=case_sensitive)


@mcp.tool(annotations=_READ_ONLY)
def validate_project(project_path: str, native_model: bool = False) -> ProjectValidation:
    """Check shallow preconditions, or use native_model=True for strict Editor-model validation."""
    return inspect_project(project_path, native_model=native_model)


@mcp.tool(annotations=_LOCAL_WRITE)
async def compile_project(project_path: str) -> CompileResult:
    """Compile an OpenPLC project using openplc-cli.

    The CLI runs in a worker thread with the documented timeout. If the request
    is cancelled or the client disconnects, the CLI process tree is terminated
    promptly instead of running to the timeout. Compilations and POU updates on
    the same project are serialized.
    """
    return await compile_openplc_project(project_path)


@mcp.tool(annotations=_READ_ONLY)
def get_diagnostics(project_path: str) -> list[str]:
    """Return diagnostics from the project's most recent completed compilation."""
    return read_compile_diagnostics(project_path)


@mcp.tool(annotations=_LOCAL_WRITE)
def create_project(
    name: str,
    path: str,
    project_type: str = "plc-project",
    language: str = "st",
    time_interval: str = "T#20ms",
) -> CreateProjectResult:
    """Create a new OpenPLC project or library under an authorized workspace root.

    ``path`` is the existing parent directory; the project directory is
    ``path/name`` and must not already exist. ``project_type`` is
    ``plc-project`` or ``plc-library``. Creation uses the official openplc-cli
    create path. Compilation is not triggered.
    """
    if project_type not in ("plc-project", "plc-library"):
        raise ToolError("project_type must be plc-project or plc-library")
    return create_openplc_project(
        name=name,
        path=path,
        project_type=project_type,  # type: ignore[arg-type]
        language=language,
        time_interval=time_interval,
    )


@mcp.tool(annotations=_LOCAL_WRITE)
def update_project_metadata(
    project_path: str,
    expected_content_hash: str,
    name: str | None = None,
    version: str | None = None,
    description: str | None = None,
) -> UpdateProjectMetadataResult:
    """Update verified editable project metadata under optimistic concurrency.

    ``expected_content_hash`` must be the ``content_hash`` from
    ``validate_project`` for the current metadata revision. ``name``
    updates ``meta.name``. ``version`` and ``description`` update
    ``library.json`` and are accepted only for ``plc-library`` projects.
    The project must be authorized and not require recovery. The project type
    is immutable; unknown metadata is preserved. Compilation is not triggered.
    """
    return update_openplc_project_metadata(
        project_path,
        expected_content_hash,
        name=name,
        version=version,
        description=description,
    )


@mcp.tool(annotations=_LOCAL_WRITE)
def clone_project(project_path: str, path: str, name: str | None = None) -> CloneProjectResult:
    """Clone recognized current-format engineering content to a new directory.

    ``path`` is the existing parent directory under an authorized workspace
    root; the clone is ``path/<name>`` (default: the source project name) and
    must not already exist. Build outputs and unrecognized sidecar files are
    not copied. The source must also be authorized and not require recovery.
    Compilation is not triggered.
    """
    return clone_openplc_project(project_path, path, name=name)


@mcp.tool(annotations=_LOCAL_WRITE)
def export_project(project_path: str, archive_path: str) -> ExportProjectResult:
    """Export recognized current-format engineering files to an MCP ZIP package.

    The package is a bounded current-format project package (ZIP of relative
    paths plus a small manifest), not an official OpenPLC archive and not a
    legacy converter. ``build/`` outputs are excluded. The archive destination
    must not exist and must be under an authorized workspace root. The source
    must also be authorized and not require recovery.
    """
    return export_openplc_project(project_path, archive_path)


@mcp.tool(annotations=_LOCAL_WRITE)
def import_project(archive_path: str, path: str, name: str | None = None) -> ImportProjectResult:
    """Import an MCP current-format project package into a new directory.

    Only recognized relative paths are extracted. Traversal, absolute paths,
    oversized entries, and packages without ``project.json`` are rejected. The
    destination must not exist. Both the archive source and destination must
    be under authorized workspace roots. This is not a PLCopen or legacy converter.
    """
    return import_openplc_project(archive_path, path, name=name)


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
