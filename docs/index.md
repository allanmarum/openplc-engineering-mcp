# Documentation index

This file is the entry point for project documentation.

The MCP server targets the [OpenPLC Editor](https://github.com/Autonomy-Logic/openplc-editor) project and exposes a small domain-oriented interface over its engineering concepts.

The documentation is organized for **progressive disclosure**: read this index first, then load only the files needed for the task at hand.

## Agent loading rule

1. Read this file first.
2. Identify the task in the routing table below.
3. Load only the listed documentation and source files.
4. Expand to other files only when the task actually requires them.
5. Treat code and tests as authoritative if they differ from documentation.

Do not load the entire `docs/` directory by default.

## Task routing

| Task | Read first | Then inspect when needed |
| --- | --- | --- |
| Understand the project quickly | [`architecture.md`](architecture.md), [`scope.md`](scope.md) | `README.md` |
| Check the frozen delivery scope, supported platform, or completion criteria | [`release-contract.md`](release-contract.md) | [`scope.md`](scope.md), [`tools.md`](tools.md), [`development.md`](development.md) |
| Prepare or reproduce the pinned validation environment | [`validation-environment.md`](validation-environment.md) | `environment/validation.json`, `scripts/bootstrap-validation.py` |
| Check OpenPLC version or project-format compatibility | [`openplc-projects.md`](openplc-projects.md), [`scope.md`](scope.md) | Upstream OpenPLC Editor PRs/releases when revalidating the boundary |
| Install, run, or inspect the server | [`getting-started.md`](getting-started.md) | `pyproject.toml`, `src/openplc_engineering_mcp/server.py` |
| Check the expanded development tool contract or lifecycle tools | [`development-contract.md`](development-contract.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/lifecycle.py`, `src/openplc_engineering_mcp/openplc/workspace.py`, `tests/test_lifecycle.py` |
| Add or change an MCP tool | [`tools.md`](tools.md), [`architecture.md`](architecture.md) | `src/openplc_engineering_mcp/server.py`, relevant `src/openplc_engineering_mcp/openplc/` module, `tests/test_server.py` |
| Change OpenPLC project discovery or validation | [`openplc-projects.md`](openplc-projects.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/project.py`, `tests/test_project.py` |
| Change execution configuration inspection | [`openplc-projects.md`](openplc-projects.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/execution.py`, `tests/test_execution.py` |
| Change physical I/O configuration inspection | [`openplc-projects.md`](openplc-projects.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/io.py`, `tests/test_io.py` |
| Change POU discovery, access, or update | [`openplc-projects.md`](openplc-projects.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/pous.py`, `tests/test_pous.py` |
| Change POU variable inspection | [`openplc-projects.md`](openplc-projects.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/variables.py`, `tests/test_variables.py` |
| Change project data-type inspection | [`openplc-projects.md`](openplc-projects.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/openplc/datatypes.py`, `tests/test_datatypes.py` |
| Change OpenPLC compilation or diagnostics | [`tools.md`](tools.md), [`architecture.md`](architecture.md) | `src/openplc_engineering_mcp/openplc/compiler.py`, `tests/test_compiler.py` |
| Change MCP registration or transport behavior | [`architecture.md`](architecture.md), [`tools.md`](tools.md) | `src/openplc_engineering_mcp/server.py`, `tests/test_server.py` |
| Add or update tests, linting, or type checking | [`development.md`](development.md) | `pyproject.toml`, relevant tests |
| Decide whether a feature belongs in the current implementation | [`scope.md`](scope.md), [`architecture.md`](architecture.md) | [`research.md`](research.md) when the research rationale matters |
| Understand the thesis / experimental role of the repository | [`research.md`](research.md) | [`scope.md`](scope.md), [`architecture.md`](architecture.md) |

## Document map

### [`getting-started.md`](getting-started.md)

Load for installation, execution, MCP Inspector, and local verification commands.

### [`validation-environment.md`](validation-environment.md)

Load for exact OpenPLC/toolchain pins, clean installation, repeated validation, and environment evidence.

### [`architecture.md`](architecture.md)

Load for system boundaries, module responsibilities, dependency direction, and process state.

### [`tools.md`](tools.md)

Load for the current MCP tools, inputs, outputs, annotations, errors, and diagnostics behavior.

### [`openplc-projects.md`](openplc-projects.md)

Load for the OpenPLC compatibility baseline, project preconditions, recognized project layout, execution configuration, physical I/O configuration, data types, POU discovery, validation, and CLI integration semantics.

### [`development.md`](development.md)

Load for tests, linting, type checking, and the expected change workflow.

### [`scope.md`](scope.md)

Load before adding new capabilities. It defines what exists now and what is intentionally absent.

### [`development-contract.md`](development-contract.md)

Load for the expanded development tool surface, D1 OpenPLC baseline, workspace mutation policy, and extension rules.

### [`release-contract.md`](release-contract.md)

Load for the frozen thirteen-tool research release contract (revision 1).

### [`research.md`](research.md)

Load only when a task depends on the research objective or experimental design of the project.

## Source map

The implementation is intentionally small and organized by domain responsibility:

| File | Responsibility |
| --- | --- |
| `src/openplc_engineering_mcp/server.py` | MCP server creation, tool registrations, annotations, and stdio entry point |
| `src/openplc_engineering_mcp/openplc/overview.py` | Concise engineering navigation composed from existing inspection operations |
| `src/openplc_engineering_mcp/openplc/project.py` | Project loading preconditions, shallow validation, parsed-document loading, configuration-resource and structure inspection, and shared source-file scanning |
| `src/openplc_engineering_mcp/openplc/execution.py` | Task and Program Instance inspection from OpenPLC execution configuration |
| `src/openplc_engineering_mcp/openplc/io.py` | Active device-board and current local physical I/O mapping inspection |
| `src/openplc_engineering_mcp/openplc/pous.py` | POU discovery, reading, and Structured Text updating, language mapping, containment checks, and name deduplication |
| `src/openplc_engineering_mcp/openplc/variables.py` | POU variable extraction from current source declarations and resource-level global variable inspection |
| `src/openplc_engineering_mcp/openplc/datatypes.py` | Project-defined data-type discovery and normalization from current `datatypes/**/*.dt` files |
| `src/openplc_engineering_mcp/openplc/workspace.py` | Authorized workspace roots and safe lifecycle source/destination resolution |
| `src/openplc_engineering_mcp/openplc/recovery.py` | Persistent metadata recovery record and unsafe-operation guard |
| `src/openplc_engineering_mcp/openplc/lifecycle.py` | create/metadata/clone/export/import project lifecycle |
| `src/openplc_engineering_mcp/openplc/compiler.py` | `openplc-cli` compilation, JSON output parsing, and process-local diagnostics |
| `tests/test_server.py` | MCP-level contract tests using the official SDK client |
| `tests/test_overview.py` | Engineering overview composition, ordering, library behavior, and errors |
| `tests/test_project.py` | Project behavior tests |
| `tests/test_execution.py` | Execution configuration behavior tests |
| `tests/test_io.py` | Physical I/O configuration behavior tests |
| `tests/test_pous.py` | POU discovery, reading, and update behavior tests |
| `tests/test_variables.py` | POU and resource-level global variable inspection tests |
| `tests/test_datatypes.py` | Project-defined data-type inspection tests |
| `tests/test_lifecycle.py` | Metadata, clone, export, import, and create policy tests |
| `tests/test_lifecycle_native.py` | Native openplc-cli create/compile evidence for the pinned Runtime v4 target when available |
| `tests/test_workspace.py` | Authorized workspace root policy tests |
| `tests/test_compiler.py` | Compiler and diagnostics behavior tests |
| `pyproject.toml` | Package metadata, dependencies, scripts, linting, and type-checking configuration |

## Documentation maintenance

Keep each document focused on one concern. When a document starts mixing unrelated concerns, split it and update this index rather than growing a single large reference file.
