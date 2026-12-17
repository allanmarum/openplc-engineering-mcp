# Expanded development contract

Contract series: **D1**, established on **2026-11-17**. Maintenance revision: **D4 (draft, second native-first increment)** — native parsing, POU creation and built-in catalog reuse; no OpenPLC pin change. D3 remains the incomplete POU lifecycle predecessor. D2 remains the predecessor, not replaced as a qualified release.

This is the **development** contract for the expanded OpenPLC Engineering MCP series. It is not a qualified release announcement and does not replace or mutate [release contract revision 1](release-contract.md). Revision 1 and its research-release evidence remain frozen in version control under their original source revision.

## Relationship to revision 1

| Item | Revision 1 (research release) | Development series D1 → D4 (draft) |
| --- | --- | --- |
| Status | Frozen scope for the thirteen-tool research interface | Evolving development surface |
| Tool count | Exactly thirteen | Twenty-seven (D2 + four POU lifecycle tools; D4 draft) |
| OpenPLC pin | `f0bb418b9c3419e573dece4222558570f6a31378` (4.2.12) | `cc4b3bf874628deae0cdf71bc1ac20ec18ee342a` (v4.4.0) |
| Qualified release claim | Qualification criteria defined; do not relabel development work as that release | No qualified-release claim |

Historical qualification records and experiment evidence that cite revision 1 stay tied to that commit. Do not rewrite them to point at D1/D2.

## Public tool surface (D4 draft)

The server exposes the following tools over local stdio through the official MCP Python SDK. Detailed parameters, return schemas, errors, and operation semantics remain in [MCP tools](tools.md).

| Tool | Permitted effect |
| --- | --- |
| `get_project_overview` | Read-only engineering summary |
| `get_project_structure` | Read-only recognized artifact inventory |
| `get_supported_languages` | Read-only language/capability matrix and graphical vocabulary |
| `list_pous` | Read-only POU discovery with structured identity fields |
| `list_datatypes` | Read-only project-defined type inspection |
| `get_execution_configuration` | Read-only Tasks and Program Instances |
| `get_io_configuration` | Read-only active-board physical I/O inspection |
| `read_pou` | Read-only source, exact-byte hash, and structured body inspection |
| `create_pou` | Guarded creation; textual/hybrid bodies and the limited LD/FBD graph-spec subset |
| `update_pou` | Legacy complete ST replacement or selected native POU fields |
| `duplicate_pou` | Copy with verified identity and exact source revision |
| `rename_pou` | Rename static proven references; refuse incomplete relevant scans |
| `delete_pou` | Delete only with a conservative absence proof |
| `list_variables` | Read-only POU declaration inspection |
| `list_global_variables` | Read-only resource global-variable inspection |
| `list_symbols` | Read-only engineering symbol discovery |
| `find_references` | Read-only incoming/outgoing reference navigation |
| `get_dependencies` | Read-only POU dependency navigation |
| `search_symbols` | Read-only project symbol-name search |
| `validate_project` | Read-only shallow checks + metadata `content_hash` |
| `compile_project` | Invoke `openplc-cli`; local build artifacts may be written |
| `get_diagnostics` | Read-only compiler-diagnostic retrieval |
| `create_project` | Create `plc-project` or `plc-library` via official CLI |
| `update_project_metadata` | Update verified metadata under optimistic concurrency |
| `clone_project` | Copy recognized current-format content to a new directory |
| `export_project` | Write an MCP current-format ZIP package |
| `import_project` | Read an MCP package into a new directory |

The discovery assertion in `tests/test_server.py` must match this exact set. Adding, removing, or renaming a tool requires an explicit contract revision of this document (D4 → D5, …).

## D4 native-first development rule

OpenPLC is authoritative for engineering semantics. Prefer the official CLI,
then an existing native function/service, then a minimal adapter, then an
upstream improvement. Custom engineering logic is a last resort; MCP-specific
authorization, process orchestration, revisions, transactions and recovery
remain local responsibilities.

D4 replaces the local variable declaration and datatype parsers with direct
calls to the pinned upstream source through a private, versioned JSON/stdin
bridge. It adds no public tools; the mutation surface has since gained the limited graph-spec subset described below.
Native parser errors are not replaced with fallback results. Canonical POU creation, new identifiers, structured declarations, graphical body shape checks and bundled signatures also use upstream implementations. See the
[installation, audit and limitations](native-first.md). D4 is not a
qualification of the incomplete D3 graphical/reference features.

## Upstream baseline (D1 / D2)

| Component | Pin |
| --- | --- |
| OpenPLC Editor / CLI | tag `v4.4.0`, commit `cc4b3bf874628deae0cdf71bc1ac20ec18ee342a`, source version 4.4.0 |
| package-lock SHA-256 | `fb3943fd0d0f2652c281c915421fb0b8ec6c549ca2ad802dca8c405e3f78a823` |
| STruC++ | 0.8.1 |
| Electron (bootstrap archive) | 37.10.3 |
| Bundled Arduino CLI | 1.4.1 (same blob as revision 1) |
| Validation target | `OpenPLC Runtime v4`, compile-only (unchanged) |

Machine-readable pins live in [`environment/validation.json`](https://github.com/allanmarum/openplc-engineering-mcp/blob/main/environment/validation.json), including the recorded candidate comparison. A later pin change requires an explicit contract revision, full compatibility requalification, and updated evidence — not an opportunistic dependency bump.

### Capability recording (D2)

| Capability | Status |
| --- | --- |
| Native project/POU persistence (current format) | Native (CLI create + Editor serializers) |
| Detailed POU language matrix | Exposed by `get_supported_languages` (D2) |
| Multilingual structured POU inspection | MCP inspection for st/il/ld/fbd/python/cpp; SFC unsupported |
| Graphical LD/FBD domain vocabulary | Exposed by `get_supported_languages` and `read_pou` graphs |
| Engineering symbol discovery | Exposed by `list_symbols` |
| Reference/dependency/search navigation | Exposed by `find_references`, `get_dependencies`, `search_symbols` |
| Variable declarations and named GVLs | Named GVLs via `list_symbols`; resource globals via `list_global_variables` |
| Custom types (`.dt`) | Native |
| Tasks and Program Instances | Native |
| Built-in/optional library references | Native built-in names and available bundled signatures via `list_symbols`; unique optional-archive matches expose callable signatures; semantic resolution remains partial |
| Device and I/O configuration | Native |
| Compilation | Native (`openplc-cli compile`) |
| Upload / runtime lifecycle / debug | Native in CLI; **not yet exposed** as MCP tools |
| Project create / metadata / clone / package import-export | Native via lifecycle tools |
| Multilingual mutation (non-ST) | **Partial, unqualified D3 draft**; textual/hybrid creation and field edits, serial LD and acyclic FBD graph-spec authoring subset |
| Runtime behavioral qualification | **NOT_YET_QUALIFIED** for Feature 02 offline surface |

## Workspace and mutation boundary (D1 / D2)

- Support only the current OpenPLC Editor project format (see [OpenPLC projects](openplc-projects.md)).
- Lifecycle source projects and import archives, as well as destinations, require resolved authorized roots from `OPENPLC_MCP_WORKSPACE_ROOTS` (`os.pathsep`-separated absolute paths). Unset configuration default-denies all five lifecycle operations. Source aliases resolving outside the roots are rejected before project content or archive entries are read.
- Create destinations, clone destinations, and import destinations must not already exist. Export archives must not already exist; an exclusive directory claim or no-clobber archive publication enforces this even if another operation races to the destination.
- `update_project_metadata` requires `expected_content_hash` from `validate_project` for exact `project.json` bytes and, for libraries with a manifest, the length-framed bytes of both metadata files. `name` updates `meta.name`. `version` and `description` update `library.json` and are accepted only for `plc-library`. Project type is immutable. Unknown metadata keys are preserved. Updates are serialized per project and staged before replacement. A private recovery record retains the original metadata bytes before publication, and partial replacement failure restores and verifies the previous revision. If rollback or cleanup fails or a transaction is interrupted, the persistent record blocks metadata/POU updates, compilation, diagnostic retrieval, clone and export until a trusted operator recovers the project. Read-only validation reports a warning. See the [recovery procedure](tools.md#metadata-recovery). This is not a crash-atomic multi-file transaction or protection against arbitrary concurrent external filesystem changes.
- Clone/export/import copy only recognized current-format engineering files (`project.json`, `library.json`, `pous/**`, `datatypes/**`, `devices/**` as recognized by the structure tool). `build/`, credentials, and unrecognized sidecar files are not included. All three operations require a recognized `library.json` for `plc-library`; shallow inspection remains unchanged. The ZIP package format is documented in [MCP tools](tools.md); it is **not** an official OpenPLC archive and **not** a legacy converter.
- Project deletion is not an implicit lifecycle operation and is not exposed.
- Compilation remains a separate explicit operation. Persistence success ≠ compiler acceptance ≠ runtime behavior.
- D3 draft adds guarded `create_pou` and field-selective `update_pou`, default-denied outside authorized workspace roots. New identities require the complete trusted native archive pool. Duplication and conservative static rename/delete use staged recoverable transactions. Graphical documentation and whole-body replacement using the limited graph-spec subset are available; declaration edits require a replacement graph. Graphical reference refactoring is partial; general graphical and dynamic refactoring remain blocked, and complete native qualification has not been established. See the [capability audit](pou-lifecycle-qualification.md).
- Feature 02 inspection tools are read-only. They apply project containment checks and never mutate sources during inspection. Python and C++ project sources are treated as data and are never executed.

## Platform support

D1/D2 retain the revision 1 qualification host baseline for environment recipes: Ubuntu 24.04 LTS x86_64, CPython 3.12.14, uv 0.13.6, local stdio. Windows hosts with a local `openplc-cli` may run native create/compile evidence for development, but do not alone establish the Ubuntu release baseline. Extending the supported baseline requires evidence and a contract revision.

## Development completion evidence (D1 / D2)

This series is complete for a given PR only when that PR records PASS/FAIL/BLOCKED/NATIVE_UNSUPPORTED for each of its acceptance items with commands, commits, and observed results. Unit tests with a substituted compiler do not replace native create/compile evidence when those are acceptance items. Offline lifecycle slices must still prove native persistence and compiler behavior for create/compile; runtime online slices are out of scope until a later PR.

## Extension policy

1. Add a tool only when it exposes a real PLC engineering operation with domain value.
2. Prefer extending an existing tool when the operation is already covered.
3. Retain prior tool semantics when possible; document intentional changes.
4. Update this contract and the exact discovery manifest in the same PR as any public surface change.
5. Preserve revision 1 and this document’s predecessors through version control; do not relabel development contracts as qualified releases.
6. Update the environment/compatibility record with exact revisions and hashes, not a moving branch name.
