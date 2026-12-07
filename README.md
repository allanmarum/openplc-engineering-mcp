# openplc-engineering-mcp

A small experimental Python MCP server that exposes domain-oriented engineering operations for the [OpenPLC Editor](https://github.com/Autonomy-Logic/openplc-editor) project.

The project uses the official Model Context Protocol Python SDK and stdio transport. Inspection tools are read-only; compilation is delegated to the authoritative `openplc-cli`.

**[Documentation](https://allanmarum.github.io/openplc-engineering-mcp/)**

## Quick start

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

The release support baseline is Ubuntu 24.04 LTS x86_64 with CPython 3.12.14. [Release contract revision 1](docs/release-contract.md) freezes the thirteen-tool research interface. The current development surface is [development contract D4 (draft)](docs/development-contract.md).

```bash
git clone https://github.com/allanmarum/openplc-engineering-mcp.git
cd openplc-engineering-mcp
uv sync --locked --python 3.12.14
uv run openplc-engineering-mcp
```

Run the test suite with:

```bash
uv run pytest
```

## Current tools

- `get_project_overview`
- `get_project_structure`
- `get_supported_languages`
- `list_pous`
- `list_datatypes`
- `get_execution_configuration`
- `get_io_configuration`
- `read_pou`
- `create_pou`
- `update_pou`
- `duplicate_pou`
- `rename_pou`
- `delete_pou`
- `list_variables`
- `list_global_variables`
- `list_symbols`
- `find_references`
- `get_dependencies`
- `search_symbols`
- `validate_project`
- `compile_project`
- `get_diagnostics`
- `create_project`
- `update_project_metadata`
- `clone_project`
- `export_project`
- `import_project`

`get_project_overview` provides an engineering navigation map; `get_project_structure` inventories recognized physical artifacts. Use specialized inspection tools for details. `get_supported_languages` reports the pinned language/capability matrix and LD/FBD vocabulary. `list_symbols`, `find_references`, `get_dependencies`, and `search_symbols` support conservative semantic navigation.

Inspection tools are read-only. D4 native-backed operations require the [pinned native bridge installation](docs/native-first.md#installation). `create_pou` and `update_pou` require authorized workspace roots. New POU identities also require the trusted server-side `OPENPLC_MCP_LIBRARY_ROOTS` configuration (complete bundled and installed `.stlib` pool). The incomplete D4 draft supports textual/hybrid creation and independent field edits, plus native serial LD and acyclic FBD graph-spec authoring; arbitrary diagram authoring and complete multilingual reference-aware lifecycle remain blocked. Conservative duplication, static rename and unreferenced deletion are available in the draft. Complete ST replacement remains available. Lifecycle tools create, update metadata, clone, export, and import current-format projects with both sources and destinations under `OPENPLC_MCP_WORKSPACE_ROOTS`. Incomplete metadata recovery blocks further unsafe operations until [operator recovery](docs/tools.md#metadata-recovery). `compile_project` requires `openplc-cli` on `PATH`.

## Documentation

Read the [published documentation](https://allanmarum.github.io/openplc-engineering-mcp/) for setup, architecture, MCP tools, OpenPLC project behavior, development, scope, and research context.

The source documentation remains in [`docs/`](docs/) and [`docs/index.md`](docs/index.md) is the entry point for agents working directly with the repository.

## Compatibility

Development contract D2 pins OpenPLC Editor/CLI to tag [`v4.4.0`](https://github.com/Autonomy-Logic/openplc-editor/tree/v4.4.0) / commit `cc4b3bf874628deae0cdf71bc1ac20ec18ee342a`, source version 4.4.0. Revision 1 historically used `f0bb418b9c3419e573dece4222558570f6a31378` (4.2.12). Follow the [reproducible validation recipe](docs/validation-environment.md) for its installation, exact compiler dependencies, Runtime v4 compile-only target, and two independent clean-environment checks.

See [OpenPLC projects](docs/openplc-projects.md) for the current-format boundary. Legacy conversion remains outside the supported scope.

## Scope

The current version covers inspection and shallow validation, multilingual structured POU inspection, language/capability discovery, engineering symbol discovery, conservative reference/dependency navigation, guarded POU creation and field editing (D4 draft), compilation via `openplc-cli`, and the lifecycle tools (create, metadata, clone, package export/import) under authorized workspace roots. full graphical/dynamic reference refactoring, arbitrary graphical authoring, data-type modification, resource-configuration modification, deployment, runtime control, variable forcing, authentication, HTTP transport, and generic shell/filesystem tools are not implemented.

See [`docs/scope.md`](docs/scope.md) for the current boundary.
