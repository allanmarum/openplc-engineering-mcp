# Architecture

## Current boundary

D4 uses a native-first integration boundary: the official CLI for supported
operations and a private Node bridge calling the original pinned OpenPLC
variable and datatype parsers and project parser/store for source inspection.
The private native project service captures a bounded, verified snapshot and
can return detailed native engineering data for domain projections. See
[native-first architecture and audit](native-first.md). Python retains
MCP schemas, containment, revision checks and transaction recovery.


```text
MCP Host / LLM Agent
        |
        | MCP over stdio
        v
OpenPLC Engineering MCP
        |
        +-- overview.py ---- composition of the inspection modules below
        |
        +-- project.py ----- current OpenPLC project files
        |
        +-- execution.py --- execution configuration in project.json
        |
        +-- io.py ---------- active device board and local physical I/O mapping
        |
        +-- pous.py -------- current OpenPLC POU source files and structured inspection
        |
        +-- variables.py --- POU and resource global variable declarations
        |
        +-- datatypes.py --- datatypes/*.dt
        |
        +-- languages.py --- language capability matrix and graphical vocabulary
        |
        +-- symbols.py ----- engineering symbol discovery
        |
        +-- references.py -- reference, dependency, and symbol search navigation
        |
        +-- graphical.py --- LD/FBD domain graph extraction
        |
        +-- lexical.py ----- comment/string-aware identifier scanning
        |
        +-- compiler.py ---- compilation and diagnostics
        |
        +-- cli.py --------- shared OpenPLC CLI execution
        |
        +-- workspace.py --- authorized roots for lifecycle sources/destinations
        |
        +-- lifecycle.py --- create / metadata / clone / export / import
```

The server provides a small domain-oriented interface between an MCP-compatible agent and a local OpenPLC engineering environment.

## Design principles

1. **Keep the boundary domain-oriented.** Expose PLC engineering operations rather than generic shell or filesystem tools.
2. **Use the official MCP SDK.** Do not reproduce transport, discovery, tool-calling, or protocol behavior already provided by the SDK.
3. **Keep OpenPLC authoritative.** Do not copy the complete OpenPLC project schema or reimplement compilation semantics inside the MCP server.
4. **Support the current project format only.** Historical OpenPLC project representations, migrations, and compatibility fallbacks are outside the architecture boundary.
5. **Prefer small functions and direct code.** Add layers only when a concrete requirement makes them necessary.
6. **Expand capabilities incrementally.** Inspection and diagnostics are read-only. Local writes are compilation, `create_pou`, `update_pou`, and the lifecycle tools in `lifecycle.py`, constrained by `workspace.py`.

## Module responsibilities

### `server.py`

Responsible for:

- creating the `MCPServer`;
- registering the public MCP tools;
- applying tool annotations;
- exposing the package entry point;
- starting the stdio server.

It should stay thin. OpenPLC-specific behavior belongs in the `openplc` package.

### `openplc/overview.py`

Composes `get_project_structure`, `list_pous`, `list_datatypes`, `list_global_variables`, `get_execution_configuration`, and, for PLC projects, `get_io_configuration`. It projects names, POU categories, board and mapping count, and recognized artifacts for initial engineering navigation. Physical I/O is `null` for libraries. Parsing, recognition, ordering, and errors remain with the existing readers; no new parser or persistent state is introduced.

`get_project_overview` provides an engineering navigation map; `get_project_structure` provides the selective physical artifact inventory. Detailed inspection remains an explicit subsequent agent choice. See [`tools.md`](tools.md#get_project_overview) for the contract.

### `openplc/project.py`

Responsible for project-level behavior shared by the other OpenPLC modules:

- resolving and checking project paths;
- reading and validating the minimum metadata from `project.json`;
- retaining the parsed project document for domain inspections that need it;
- providing the shared `data.configuration.resource` lookup;
- enforcing the minimum project preconditions;
- providing shallow project validation;
- listing relevant project files;
- providing the shared recognized-source-file scan used by POU and data-type discovery.

### `openplc/execution.py`

Responsible for configured execution-model inspection:

- reading `data.configuration.resource` from the validated project document;
- validating the Task and Program Instance fields required by the public contract;
- preserving cyclic IEC interval strings while returning no interval for interrupt Tasks;
- returning only Tasks and Program Instances, not neighboring configuration data.

### `openplc/io.py`

Responsible for configured local physical I/O inspection:

- applying the shared project-loading preconditions;
- reading the selected `deviceBoard` from the current device configuration;
- reading and validating the canonical per-board `DevicePin` mapping;
- returning only the active board's `pin`, `pin_type`, `address`, and optional `alias`;
- rejecting historical pin-mapping representations instead of migrating them;
- keeping communication settings, VPP vendor data, variables, and runtime state outside the contract.

The module is deliberately a focused device-I/O reader rather than a generic JSON or device service layer.

### `openplc/pous.py`

Responsible for POU behavior:

- discovering Programs, Function Blocks, and Functions from current POU source files;
- reading POU content by domain name and returning an exact-byte content hash;
- deriving structured identity fields (body kind, documentation, return type, analysis completeness);
- mapping recognized source suffixes to reported languages;
- returning deduplicated, sorted POU information;
- replacing an existing ST source or selected POU fields with identity validation, required optimistic concurrency, and atomic single-file replacement; D3 draft creation uses `pou_lifecycle.py` and lossless envelopes in `pou_source.py`.

Structured inspection never mutates sources. Graphical domain extraction lives in `graphical.py`.

### `openplc/languages.py`

Responsible for the pinned language/capability matrix (`get_supported_languages`) and LD/FBD engineering vocabulary. It does not open project files.

### `openplc/symbols.py`

Responsible for engineering symbol discovery across elementary types, project data types, GVLs, globals, built-in names, libraries, tasks, instances, I/O aliases, communication objects, and POUs.

### `openplc/references.py`

Responsible for conservative reference/dependency/symbol-name navigation. It reuses `lexical.py` for comment/string-aware scanning and `graphical.py` for LD/FBD sites. ST/IL use sites are classified from statement-level assignment analysis against blanked body text; graphical sites use native node kinds (contact/coil/input-variable/output-variable/in-out/block). GVL members are resolved through the same symbol index as `list_symbols` (`Plant.SharedFlag` qualified identities). A private scoped STruC++ analyzer over a verified native byte snapshot confirms direct project-function calls in self-contained ST Programs/Functions/simple FB bodies using AST identity and native scope lookup. Persisted UTF-16 positions are checked against exact body tokens. Native scope lookup also identifies direct local FB instances and their project-defined type and bare local variables in qualified ST access roles. Reuse the pinned compiler's argument binder for actual input/output/in-out direction on those qualified calls. Instance call coordinates name the instance token; declaration replacement remains a separate proof. Native schema-to-build IR/configuration and GVL backing type generation provide limited scalar global/member proof through the compiler's validated VAR_EXTERNAL model. Generated analysis declarations do not alter the project, and line insertions are mapped back to persisted coordinates. Other plausible body sites are unresolved candidates, not unique binding proof. Structural declaration/task edges retain their stored relation semantics. Completeness remains partial. Python/C++ sites remain unsupported and are excluded from dependency edges.

### `openplc/graphical.py`

Responsible for parsing current-format POU envelopes and extracting LD/FBD domain graphs with stable node/port/edge identifiers.

### `openplc/lexical.py`

Responsible for blanking comments and string literals and extracting identifier and dotted qualified-name tokens for reference analysis. It is not a general IEC parser.

### `openplc/variables.py`

Responsible for variable inspection:

- resolving the POU through the shared `read_pou()` behavior;
- extracting variables from current POU source declarations using the block classes and restrictions the OpenPLC Editor applies;
- preserving declaration order and declaration-level type strings;
- listing resource-level global variables from `data.configuration.resource.globalVariables`;
- raising tool errors when declarations cannot be interpreted reliably.

### `openplc/datatypes.py`

Responsible for project-defined data-type inspection:

- reading canonical `datatypes/**/*.dt` files;
- parsing only the enumerated, structure, and array forms persisted by the current OpenPLC Editor;
- enforcing the `.dt` filename as the data type identity;
- returning domain-readable declared types without exposing OpenPLC's internal variable-type objects;
- raising tool errors instead of returning partial results for malformed definitions.

It is deliberately not a generic IEC parser or a data-type service layer.

### `openplc/workspace.py`

Responsible for authorized workspace roots (`OPENPLC_MCP_WORKSPACE_ROOTS`), project-name validation, and safe resolution of lifecycle sources and destinations. Unconfigured roots default-deny lifecycle operations.

### `openplc/lifecycle.py`

Responsible for project lifecycle: official-CLI creation, verified metadata updates with optimistic concurrency, recognized-file clone, MCP current-format package export/import, and failure cleanup that removes only destinations the operation created.

### `openplc/recovery.py`

Persistent original-metadata recovery record and fail-closed guard. Lifecycle updates create the record before replacing metadata and clear it only after completion or verified rollback. Compilation, POU updates and lifecycle source operations check the guard under their project operation lock. See [metadata recovery](tools.md#metadata-recovery).

### `openplc/compiler.py`

Responsible for compiler behavior:

- validating the project through the shared `load_project()` preconditions;
- delegating compilation to `openplc-cli`;
- parsing non-empty CLI `stdout` as JSON;
- capturing non-empty `stderr` lines as diagnostics;
- keeping the latest diagnostics in process memory per resolved project path.

### `openplc/cli.py`

Shared CLI resolution, bounded execution, process-tree termination, and interruption handling for compilation and project creation. It does not interpret domain-specific CLI output or mutate project metadata.

## Dependency direction

```text
server.py
   ├── openplc.overview
   ├── openplc.project
   ├── openplc.execution
   ├── openplc.io
   ├── openplc.pous
   ├── openplc.variables
   ├── openplc.datatypes
   ├── openplc.languages
   ├── openplc.symbols
   ├── openplc.references
   └── openplc.compiler

openplc.overview ──► openplc.project, openplc.pous, openplc.datatypes,
                    openplc.variables, openplc.execution, openplc.io
openplc.execution ─► openplc.project
openplc.io ─────────► openplc.project
openplc.pous ──────► openplc.project, openplc.compiler, openplc.recovery, openplc.graphical
openplc.variables ─► openplc.pous, openplc.project
openplc.datatypes ─► openplc.project
openplc.languages ─► (stdlib + MCP errors)
openplc.symbols ───► openplc.project, openplc.datatypes, openplc.execution, openplc.io,
                     openplc.variables, openplc.pous
openplc.references ► openplc.project, openplc.pous, openplc.datatypes, openplc.variables,
                     openplc.graphical, openplc.lexical, openplc.symbols, openplc.execution
openplc.graphical ─► (stdlib + MCP errors)
openplc.lexical ───► (stdlib)
openplc.compiler ──► openplc.project, openplc.cli, openplc.recovery
openplc.lifecycle ─► openplc.project, openplc.workspace, openplc.compiler, openplc.cli, openplc.recovery
openplc.project ───► openplc.recovery
openplc.recovery ──► (stdlib + MCP errors)
openplc.workspace ─► (stdlib + MCP errors)
```

`project.py` does not depend on the execution, I/O, POU, variable, data-type, language, symbol, reference, or compiler modules. It is the shared lower-level dependency for local project loading, current configuration-resource lookup, and recognized source-file discovery.

There are no service, repository, adapter, client, project-version resolver, or one-file-per-tool layers.

## State

Most behavior is stateless. Lifecycle operations are stateless aside from filesystem effects. The only current process state is the latest compiler diagnostics stored by `openplc/compiler.py` for each resolved project path. This state is replaced by a later completed compilation of the same project, and dropped when `openplc/pous.py` physically replaces a POU or when a compilation attempt produces no new result; it disappears when the server process stops.

Alongside the diagnostics, `openplc/compiler.py` keeps one lock per resolved project path. `compile_project` (executed as a cancellable async tool whose CLI runs in a worker thread), `create_pou`, `update_pou`, metadata updates, and source snapshots for clone/export hold that lock for their mutations or reads, so same-project operations serialize. Metadata and POU changes invalidate cached diagnostics. Read-only tools take no lock, and different projects never share one.

## Transport

The current transport is stdio through the official MCP Python SDK.

The SDK executes synchronous tools on worker threads it will not interrupt, so `compile_project` is registered as an async tool: it awaits the CLI worker thread in a cancellable way and terminates the CLI process tree when the request is cancelled or the client disconnects, instead of leaving the compilation running until the timeout. HTTP transport, authentication, deployment, and runtime control are outside the current implementation boundary. See [`scope.md`](scope.md).
