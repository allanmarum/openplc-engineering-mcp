# D4: Native-first architecture (second increment)

Status: **development draft**, not a qualified release. The pinned OpenPLC
Editor 4.4.0, STruC++ 0.8.1 and Runtime v4 target are unchanged. The public
27-tool MCP interface is unchanged.

## Boundary and decision rule

Use the official CLI when it exposes the operation; otherwise call the
original upstream service, parser, serializer or store action. Add only a
thin adapter. Prefer a small upstream change over a second engineering
implementation. Local implementation is justified for MCP contracts,
authorization, containment, revision tokens, staging, rollback, recovery,
process management, auditability and explicit conservative safety checks.

```text
MCP client -> Python MCP server -> official OpenPLC CLI (create/compile)
                               -> JSON/stdin native bridge -> pinned OpenPLC modules
                               -> workspace/revision/transaction policy
```

The bridge delegates variable and datatype parsing to
`parseVariableDeclarations` and `parseDataTypeFromText`. New POU identities,
file destinations, empty bodies, serialization and structured declarations
use the native identifier validator, extension mapping, factory, serializer
and variable-set validator. Graphical body recognition uses the native shape
predicate; domain projection remains local. Built-in symbols and signatures
use the pinned registry, keyword table and native archive/pin resolvers.
Private round-trip operations provide compatibility evidence.
These are not new MCP tools. Native errors propagate instead of silently
falling back to another grammar. The public variable and datatype result
shapes are mapped from the native model; the datatype filename mismatch
diagnostic now uses native wording. No code in PLC bodies is executed.

The bridge receives source text and bounded operation parameters, not paths
to agent projects. Python keeps path checks and exact source envelopes
(including untouched bytes when editing). It uses a fixed, one-shot Node
process with a timeout and a versioned JSON protocol. A missing or
incompatible installation fails closed when native parsing is required.
The administrator must install the bridge in a trusted, non-project
directory and control its environment; revision/lock/version checks are
not a sandbox or attestation of arbitrary installed dependency bytes.

## Installation

The existing full environment bootstrap now supplies native bridge settings
to its tests. For parser-only development, install the same pins without
Electron or a compiler build:

```sh
python3 scripts/bootstrap-validation.py --root /absolute/path/native-env --bridge-only
export OPENPLC_MCP_NATIVE_ROOT=/absolute/path/native-env/openplc-editor
export OPENPLC_MCP_NODE=/absolute/path/native-env/node-v22.23.5-linux-x64/bin/node
uv sync --locked
uv run pytest
```

The native root and Node executable must also be available in the environment of an
installed MCP server. The first is a clean checkout at the pinned revision;
the second is the absolute pinned Node executable (or it may be on PATH).
The existing lockfile provides ts-node, TypeScript, and tsconfig-paths
4.2.0 (integrity in the pinned upstream package lock) for loading original
source modules and resolving the upstream aliases. No new dependency lock,
vendored upstream implementation, npm install with scripts, or moving
upstream version is introduced. Use the existing full bootstrap for CLI
create/compile qualification.

## Native reuse audit

Scope: all modules in `src/openplc_engineering_mcp/openplc/`, compared to
the pinned upstream tree. "Later" means a proposed migration, not
implemented or qualified by this increment. CLI `inspect` only implements
I/O image inspection, not arbitrary source/model navigation.

| Module | Current role / duplicated rule | Native counterpart / CLI | D4 disposition and required tests |
| --- | --- | --- | --- |
| `__init__.py` | Package marker | None | Retain. Import/packaging smoke. |
| `cli.py` | Process launch, timeout and tree cleanup | Official CLI | Retain process boundary. Timeout/cancellation tests. |
| `compiler.py` | Compile, diagnostics, project lock | `cli/commands/build.ts` | Retain CLI orchestration; do not transpile locally. Test native compile and lock/diagnostics. |
| `project.py` | Recognized file scanning, metadata, project type, containment and hash | `backend/editor/services/project-service`, `parseProjectFiles`, `cli/project/load.ts`, store | Native snapshot parser and in-memory store loading verified on a CLI-created FBD project; public project reader migration remains open. Retain exact byte and path checks. Test malformed, symlink and metadata revisions. |
| `overview.py` | MCP summary composition | Native project model | Retain result composition; inherit native inspection results. Contract tests. |
| `pous.py` | POU identity, extension/folder mappings, envelope inspection, revision and atomic writes | `pou-file-extensions.ts`, `pou-text-parser.ts`, POU service | Creation destinations use native mappings; retain discovery, file policy and atomic publication. Test all 14 combinations, exact bytes and invalid identities. |
| `pou_source.py` | Lossless split, local identity/envelope rules and serializer | `matchPouHeader`, `extractVariablesSection`, `serializePouToText`, signature serializer | Retain exact span preservation and conservative ambiguity rejection until native spans qualify; native serializer roundtrip tested here, not used to rewrite arbitrary formatting. New identities and canonical creation use native validation and serialization. Test CRLF/BOM, untouched sections and malformed envelopes. |
| `pou_lifecycle.py` | Creation, duplicate/rename/delete, local empty graphical shapes and namespace checks | POU service, native store, `createPouObject` and name-collision actions | Native creation factory and declaration validation; retain workspace and transactional publication. Test no-clobber, name collision and all legal combinations. Public serial LD and acyclic FBD authoring via graph_spec. |
| `pou_namespace.py` | Library archive interpretation and namespace collision checks | `parseStlibArchive`, `selectBuildLibraryArchives`, `stlibToSystemLibrary`, `elementNameCollision`, `newGlobalNameCollision` | Native archive metadata and callable inventory, native GVL/resource collision checks; retain conservative physical, raw-manifest and trusted-pool safeguards. Test active/missing/ambiguous libraries, namespace and concurrent changes. |
| `pou_refactor.py` | Conservative exact-span reference change plans | `findAllReferencesToVariable`, datatype and GVL reference helpers, `searchProject` | Retain absence/proof gate and byte patches; later replace semantic discovery. Upstream reference helpers not proven complete for all languages/graphs. Test incomplete analysis refusal and safe rename/delete. |
| `graphical.py` | Local POU/JSON extraction and graph normalization | Native POU parser, `flow-schemas.ts`, `buildRungFromSpec`, LD/FBD node builders, `restampFlowBlockVariants`, layout | Native body shape recognition, shared lossless source envelope and local domain projection. Test graphical shape, connected rung and pin signatures; Private connected LD and FBD factory/compile probes; Public graph-spec authoring now has timer-network compile evidence. |
| `variables.py` | POU declarations and resource globals | `parseVariableDeclarations`, `classifyType`, declaration generator, `applyVariablesToText` | **Replaced source grammar**; resource globals now use the native resource schema and stored-text projection. Exact local envelope isolates declarations from opaque body. Test grouped names, multiline, comments, locations, invalid declarations and all languages. |
| `datatypes.py` | .dt discovery and STRUCT/ENUM/ARRAY parser | `parseDataTypeFromText`, `serializeDataTypeToText` | **Replaced grammar**; retain containment/discovery and result mapping. Native type aliases unsupported. Test roundtrip, name mismatch, fields/arrays and malformed data. |
| `lexical.py` | Comment/string-aware token spans | `tokenizeStTriviaLine`, `blankTrivia` in variable-declarations | Shared conservative offset scanner recognizes nested comments and IEC escapes; semantic discovery remains separate. Test nested comments, IEC escapes and Unicode offsets before migration; hybrid bodies not ST. |
| `references.py` | Symbol resolution, read/write/call heuristics and dependency links | variable/data-type/GVL reference helpers, `searchProject`, STruC++ | Stage 5 first increment: scoped STruC++ AST/symbol-table proof for direct ST project-function calls, exact persisted/body coordinate mapping, and native GVL projection. Other body sites remain explicit candidates; strict whole-project search and type/GVL impact are supplemental. Scoped native direct FB instance binding and bare local variable read/write/call evidence now supplement direct function calls. Local identities use POU.Variable; instance-token positions are navigation evidence, not type replacement spans. Reuse STruC++'s native declared-call/instance signatures and argument binder for qualified project function/FB actual directions, including paired potential read/write sites for VAR_IN_OUT. Native datatype declaration bindings identify unique physical `.dt` files in the analyzed AST and symbol tables, including direct POU variable/array-element and Function return types, with shared declaration-level navigation/dependency sites and no fabricated body coordinates. Simple resource globals and GVL members reuse the native schema-to-build IR and emitted configuration/backing types, plus the compiler project-model external validation and exact persisted coordinate mapping. Fixed-size array FB calls and non-reference local aggregate element/member access now reuse native array shape and access resolution, with verified physical type and scope identities. Root access is not runtime element identity. The native terminal member declaration and bound formal slot support cross-POU `POU.Variable` and `DataType.Member` navigation with verified root/callee/label anchors, not editable field spans. Selected archive FB inheritance and public method calls reuse native lineage and bound signatures with complete selected ancestor/member identities, including verified overrides and supported access-path receivers. Project-authored extended FB headers, arbitrary nested FB body calls, incomplete method exports, interface dispatch, complex configuration variables/access chains, program instances, unsupported library contexts, graphical and mixed-language binding qualification remain pending. Explicit installed library references use the verified native archive selection and pinned bundled context, then STruC++ native symbol registration and argument binding for simple direct calls. Qualified library::callable identities are navigation-only; build/link availability, variadic calls, overlapping bundled/explicit names and complex instances remain unqualified. |

Mixed ST/LD/FBD signature navigation reuses the native graphical parser, flow schemas and Editor ST signature serializer. Only persisted ST body coordinates are projected; native direct scalar variable references additionally use verified graphical node/rung identity. Graphical block and pin navigation additionally reuses native FB signature resolution, native compiler declaration slots and Editor variable impact. Concrete project functions/FBs and unique bundled/selected FBs require matching scoped instance, complete cached scalar signature and verified node/pin/edge anchors. Project formal transfers and LD connected-variable roles share the reference/dependency snapshot. Resource globals use verified persisted VAR_EXTERNAL identity; GVL members reuse the original graphical body in native schema-to-IR lowering and bind the generated external and backing struct/member. Direct nodes and supported connected pins share the native metadata, type and write-role checks, exact node/rung anchors and dependency snapshot. Reject shadowed externals, stale types and constant/input-address writes. Generic, extensible, in-out and complex graphical bindings and unsupported language contexts remain partial.

Optional Editor search and variable impact reuse the scoped semantic byte snapshot when available. They remain independent candidate evidence, including textual comment/string matches and incomplete global scope; they never authorize POU mutation. Rename and deletion retain their separate exact-token, opaque-code, graph, revision and transaction checks even when navigation reports a resolved site.
| `symbols.py` | Engineering symbol inventory, type/library vocabulary | store project model, `IEC_BASE_TYPES`, `stlibToSystemLibrary`, `resolveFunctionBlockPins` | Native built-in vocabulary and bundled signatures; native reference schema and exact optional-archive resolution from a shared verified pool. Physical POU identity discovery remains scoped. Project-level semantic resolution remains partial. Test resource/GVL/library namespaces and missing libraries. |
| `languages.py` | Local matrix and LD/FBD vocabulary | `pou-file-extensions.ts`, native node builders, flow schemas | Derive legal kinds/extensions from native constants and file mappings, check native node/placement vocabulary. Retain descriptive metadata and MCP-specific supported/blocked capabilities. Test matrix; SFC remains unsupported. |
| `execution.py` | Task and Program Instance normalization | Project service, loaded store configuration | Native Task and Instance schemas; retain scoped MCP projection and integer priority guard. Test missing and malformed configuration. |
| `io.py` | Device board and local pin configuration | CLI `inspect image`, hardware module, `buildIoDiagnostics`, project model | Native device board/pin schemas; explicit current-format guard. CLI image inspection is not equivalent to stored pin configuration. Test active board and pin values. |
| `lifecycle.py` | CLI create, metadata update, clone/export/import | CLI create, native project service; MCP ZIP is not native | Retain workspace/package/security/transaction rules; later native metadata and engineering validations (including time intervals). Test no-clobber, archive traversal, rollback, native create. |
| `workspace.py` | Authorized roots, path rules, destination policy | No equivalent MCP authorization | Retain, separate from IEC name validation. Test aliases and default denial. |
| `pou_transaction.py` | Stage, exact revision, rollback, recovery record | No equivalent MCP transaction | Retain. Test partial publication, race and rollback/recovery. |
| `recovery.py` | Persistent guard and recovery metadata | No equivalent MCP transaction | Retain. Test interrupted recovery and operation blocking. |

Full store integration, full semantic reference resolution, arbitrary graphical
authoring and runtime/debug are not qualified
by this PR. Limited graph-spec authoring is exposed; no online capability is advertised. The
upstream serializers may normalize arbitrary formatting; canonical fixture
roundtrip success does not establish general exact-byte preservation.

The one-shot TypeScript loading path retains process isolation. A thread-safe
128-entry LRU caches small successful non-sensitive pure results by exact
request and trusted installation; ordinarily requests and results must each
fit 64 KiB.
Whole-project and communication projections are excluded from this cache.
Native library manifest metadata may be cached by exact request SHA-256
rather than the archive bytes, with the same bounded result size and LRU;
installation identity is checked before every hit. Installation identity
is checked even on a hit, and each response is decoded independently. Errors
are never cached. Cold starts and large operations still pay startup cost;
performance and a persistent or prebuilt bridge are not yet qualified.

Opt-in library references can resolve native callable signatures from a unique
name/version match in the administrator-configured archive pool. Missing,
ambiguous, invalid and unconfigured archives remain explicit partial results.
The archive is read as data, hash-checked against the inspected pool, and
passed as text to the pinned native parser; no project-supplied path is used.
This does not prove complete semantic resolution of library calls or types.

The connected FBD probe also loads the exact CLI-created project snapshot
through the upstream project parser and in-memory store, verifying POU identity,
tasks and instances without parser warnings. This is development evidence, not
a replacement for the public shallow inspection and mutation safeguards.

## Domain graph authoring

The existing create_pou and update_pou tools accept an optional graph_spec.
This is a whole-body replacement, not a node-level patch. The revision,
workspace and atomic-publication guards remain unchanged.

LD accepts rungs, each with optional comment and elements. A contact or coil
has kind, variable and optional variant. Contacts/coils bind declared BOOL
variables. Each serial rung ends in one coil. A block element has kind
"block", block_type, instance_name and optional pins (pin/variable pairs).
Native concrete IEC standard FB signatures and native rung construction
are used. Empty rungs clears the body.

FBD accepts nodes, edges and optional comment. A variable node has id, kind
("input-variable" or "output-variable") and variable. A block node has id,
kind "block", block_type and instance_name. An edge has source, source_port,
target and target_port. Ports are native handle identifiers (for example
output-variable, input-variable, or TON IN/PT/Q/ET). Empty nodes and edges
clears the body. Networks must be acyclic with compatible connected inputs
and a single driver per input. The native node factories and flow schemas
construct the persisted body.

Both subsets require declared variables and concrete standard FB instances.
Parallel LD branches, generic or project-defined blocks, in-out pins and
arbitrary raw graphical JSON remain outside this authoring subset. Existing
graphs are still inspectable. Compile explicitly for compiler validation.
The public LD and FBD timer networks have compiled on the development host.


## Native model inspection

D4 offers opt-in native model inspection through the existing 27 tools.
Use native_model=true with get_project_overview or validate_project, and
native_evidence=true with find_references. The bridge passes a bounded
read-only snapshot of current-format files to parseRawProjectFiles and the
native createOpenPLCStore. Legacy embedded files, duplicate POU identities,
symlinks, and changed snapshots fail closed. Native parser warnings and
silent changes to persisted POU bodies are not accepted as a valid model.
The default shallow contracts remain unchanged.

Native reference evidence includes literal Editor project search candidates,
the Editor's data-type and GVL impact functions, and, for self-contained
ST sources without external globals, GVLs or optional libraries, STruC++
analyze and collectReferences. The latter runs analysis only, without
code generation or PLC execution. It reports AST references and native
resolved types, with locations mapped to the original source files.
Analysis errors suppress AST reference evidence; mixed-language or unsupported
project models report an explicit unsupported status. The native evidence is
whole-project and separate from the existing conservative directional
reference index. Neither search matches nor a successful native analysis
alone prove a unique binding of every same-named variable. No reference
rewrite or deletion is authorized by this optional evidence.

The shared private `capture_native_project` service collects a bounded,
immutable byte snapshot and validates metadata from those same bytes. Its
full engineering snapshot hash frames sorted relative paths and file content;
it is distinct from the existing public metadata-only revision token.
`inspect_native_project(..., include_model=True)` additionally exposes the
native POU, datatype, resource, GVL, library, server, remote-device and device
configuration data to future Python domain projections. The detailed model is
not exposed by existing public tools. It includes shared domain projections
for POU interfaces and datatypes, using the same native mapping functions as
the scoped declaration and datatype readers. The native whole-project parser
must agree with the independently isolated POU header, body and interface.
Incomplete native responses are rejected;
parser warnings suppress the detailed projection. Existing shallow inspection
and opt-in public native evidence semantics remain unchanged.

The snapshot is limited to 3 MiB of recognized files, including project.json,
and the bridge's 8 MiB request bound. This is not an atomic multi-process
filesystem snapshot.

### Scoped project inspection (D4 migration increment)

Physical POU inventory is shared by structure, shallow overview, source
selection and strict native snapshot inspection. Overview does not read POU
bodies. Targeted POU and declaration reads select one physical source and
read its bytes once; unrelated unreadable/malformed POUs do not affect them.
Structured POU inspection uses the native header/documentation helpers on
the losslessly isolated segments. Exact source, revision tokens and body
boundaries remain local, because the pinned whole-POU parser can truncate
bodies containing quoted or commented terminal keywords. Native header
failure is reported as unsupported structured inspection, not replaced by a
second semantic parser. Repair visibility and compilation remain independent.

Default shallow navigation is intentionally distinct from strict
`native_model=true` validation. Replacing it with whole-project parsing
would reject sparse, malformed or repairable projects and change existing
tool contracts. Scoped declaration and datatype readers already invoke
native parsers, and share their projections with the strict model.
### Scoped execution and device configuration (D4 stage 3)

Execution tasks, program instances, resource globals, GVLs, stored board
selection and per-board pins now use the pinned Editor's exported schemas.
The scoped adapter validates only the requested collections: absent optional
collections remain empty and invalid unrelated POUs cannot prevent repair
navigation. No compiler, runtime connection or live I/O read occurs. The
existing public projection keeps stored order, integer task priorities,
null interrupt intervals, global scope and declared type text. All per-board
pin entries are validated before the active board is projected. Native
legacy flat arrays and name-to-alias migration are explicitly refused.

Communication symbols use the native server/remote schemas, canonical split
JSON files and native OPC-UA address-space / Modbus I/O group fields. Split
files take precedence over previously supported embedded collections; invalid
split files fail rather than falling back. Only existing navigation fields
are exposed, not connection details, passwords or certificates. Embedded
collections are not migrated and must themselves validate when used.
The strict native snapshot shares configuration projections with the scoped
readers; explicit native validation still rejects unsupported legacy
representations. Scoped configuration and strict project operations do not
introduce public schemas or runtime capabilities.

Communication and whole-project requests are not cached because persisted
communication configuration can contain credentials. Scoped device file
reads are contained and size-bounded; as before, sequential reads are not
an atomic filesystem snapshot.
Native search and analysis evidence are capped at 250 returned entries per
collection. Full mixed-language semantic resolution and online operations
are not claimed.

### Symbols, libraries and language capabilities (D4 stage 4)

The native archive parser supplies the trusted-pool manifest identity,
version and callable/export inventory. The same parsed archive format feeds
the existing native system-library and FB pin projection. Scoped library
discovery validates project opt-in references with the native schema and
resolves them against a shared pool snapshot; exact names/versions and a
unique archive are required for an available signature result. An absent
version requires a unique name. The pool is rescanned before reporting
signatures to detect changes and newly introduced duplicates. Missing,
ambiguous, invalid and unconfigured archives remain explicit. Native
signature metadata does not establish that a callable can be compiled with
the currently enabled libraries or resolved uniquely in a particular body.
The MCP deliberately enforces exact requested versions for qualification,
even though the pinned native build selects installed archives by name.
The private opt-in selection adapter invokes upstream
`selectBuildLibraryArchives` over verified unique-name metadata, excluding
ambiguous candidates before the upstream name map. It preserves native
selection order and deduplication but intentionally does not reconstruct
the build's implicit bundled archives or claim compiler availability.
An exact-version signature result can still describe one installed archive
when another version shares its name; its reason identifies that ambiguity.
Identity mutation requires a unique active name and a matching requested
version. Native library signature projection refuses duplicate
case-insensitive FB names instead of attributing the first native pin
resolution to multiple declarations. Registry archive paths, names and
versions must agree with the native parsed archive. Archive reads and native
requests are size bounded.
The strict private project model also projects project-defined function
interfaces and native `resolveFunctionBlockPins` results (formal pins only);
the public POU symbol still exposes only its documented identity fields.

Namespace checks invoke the Editor's `elementNameCollision` for the
persisted GVL and resource-global names and native library callable
inventory. The generated GVL backing type is now reserved. Physical source
and datatype identities, unreadable artifacts, HMI/device/EtherCAT names,
raw manifest exports, exact revision checks and transaction policy remain
conservative Python guards. Native archive failure blocks identity
mutation; no code or library contents are executed. This is not a complete
semantic binding or compiler availability proof.

Language kinds and file extensions come from native UI constants and
extension helpers, including the SFC stub without an extension. LD/FBD
node kinds and LD placement variants are checked against the pinned node
schemas and placement catalog. The FBD enum's `connection` spelling is
not the actual public connector/continuation placement vocabulary.
Descriptive port metadata and qualification states stay MCP policy;
recognition never implies runtime support or unrestricted graphical writes.
The current 27 public schemas remain unchanged.

### Simulator and debugger development evidence

At the pinned Editor revision, the upstream CLI simulate and debug-policy
unit suites and simulator-debug-session and wasm-simulator-debug suites
passed locally (4 suites, 41 tests). This qualifies the tested upstream
components, not an installed MCP online interface or physical PLC runtime.
The existing compile-only baseline and 27-tool scope remain unchanged.

A local, isolated CLI-created ST project was also built and executed with
the actual simulator. The native toolchain compiled 25 files, linked and
loaded simulator.wasm, started execution, and returned success on SIGINT.
Reproduce this opt-in start/stop check with the pinned installed CLI on
PATH and OPENPLC_MCP_QUALIFY_SIMULATOR=1 uv run pytest
tests/test_native_simulation.py. The test uses a disposable project and
user-data directory; it does not upload, attach to, or control a PLC.
