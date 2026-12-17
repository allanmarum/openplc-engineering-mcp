# MCP tools

The [development contract](development-contract.md) records the current D4 draft tool surface. [Release contract revision 1](release-contract.md) remains the frozen thirteen-tool research interface. This document is the source for detailed inputs, outputs, errors, and operation semantics.

The current server registers the twenty-seven domain-oriented tools listed in the [development contract](development-contract.md). All tools use `open_world_hint: false`. Inspection and diagnostics tools are read-only. Local-write tools are `compile_project`, `create_pou`, `update_pou`, `duplicate_pou`, `rename_pou`, `delete_pou`, `create_project`, `update_project_metadata`, `clone_project`, `export_project`, and `import_project`. Compilation may write local build artifacts through the OpenPLC CLI; lifecycle sources and destinations are constrained by `OPENPLC_MCP_WORKSPACE_ROOTS`.

The public registrations live in `src/openplc_engineering_mcp/server.py`. OpenPLC behavior is grouped by responsibility under `src/openplc_engineering_mcp/openplc/`.

All project-inspection tools target the **current OpenPLC Editor project format only**. Historical project representations and backward-compatibility parsing are outside the supported contract. See [`scope.md`](scope.md).

| Tool | Read-only | Purpose |
| --- | --- | --- |
| `get_project_overview` | yes | Orient further inspection using a concise engineering navigation map |
| `get_project_structure` | yes | Inspect recognized files in an OpenPLC project |
| `get_supported_languages` | yes | Discover languages, POU kinds, capabilities, and LD/FBD vocabulary |
| `list_pous` | yes | Discover Programs, Function Blocks, and Functions with structured identity |
| `list_datatypes` | yes | Inspect project-defined enumerated, structure, and array data types |
| `get_execution_configuration` | yes | Inspect configured Tasks and Program Instances |
| `get_io_configuration` | yes | Inspect the selected device board and its active local physical I/O mapping |
| `read_pou` | yes | Read a POU by domain name with structured body inspection |
| `create_pou` | no | Create a canonical POU with absence precondition (D3 draft) |
| `update_pou` | no | Replace ST source or edit selected POU fields (D3 draft) |
| `duplicate_pou` | no | Duplicate POU with verified identity (D3 draft) |
| `rename_pou` | no | Rename POU and proven static references (D3 draft) |
| `delete_pou` | no | Delete a POU only after a relevant absence proof (D3 draft) |
| `list_variables` | yes | Inspect variables declared by a POU |
| `list_global_variables` | yes | Inspect the project's resource-level global variables |
| `list_symbols` | yes | Discover engineering symbols (types, GVLs, builtins, libraries, tasks, I/O, communication, POUs) |
| `find_references` | yes | Find incoming or outgoing references to a symbol with resolution status |
| `get_dependencies` | yes | Return outgoing and incoming project-level dependencies for one POU |
| `search_symbols` | yes | Search project engineering symbols by name |
| `validate_project` | yes | Check the MCP's shallow project preconditions |
| `compile_project` | no | Compile through `openplc-cli` |
| `get_diagnostics` | yes | Return diagnostics captured from the latest compilation |
| `create_project` | no | Create a PLC project or library via official `openplc-cli create` |
| `update_project_metadata` | no | Update verified project/library metadata with optimistic concurrency |
| `clone_project` | no | Copy recognized current-format content to a new directory |
| `export_project` | no | Write recognized content to an MCP current-format ZIP package |
| `import_project` | no | Import an MCP package into a new directory |

## `get_project_overview`

Input: `project_path: str` (required), `native_model: bool = false` (optional).

Returns a concise engineering navigation map:

```json
{
  "name": "Conveyor",
  "type": "plc-project",
  "pous": {"programs": ["MAIN"], "function_blocks": ["Motor"], "functions": []},
  "datatypes": ["MotorState"],
  "global_variables": ["EmergencyStop"],
  "execution": {"tasks": ["MainTask"], "program_instances": ["MainInstance"]},
  "io": {"device_board": "Arduino Uno", "mapping_count": 1},
  "files": ["datatypes/MotorState.dt", "devices/configuration.json", "devices/pin-mapping.json", "pous/function-blocks/Motor.st", "pous/programs/MAIN.st", "project.json"]
}
```

All fields are present. POUs are grouped names from `list_pous`, including its global name deduplication and ordering. Data-type names follow `list_datatypes` order; resource global variable names, Task names and Program Instance names retain their dedicated readers' stored order. `mapping_count` counts the active board's I/O points only. Missing optional collections are empty; a PLC project without explicit board selection uses the existing `OpenPLC Simulator` default. For `plc-library`, `io` is `null` and physical I/O files are not parsed; other summaries follow the same readers, with empty execution collections when configuration is absent.

`files` is exactly the sorted, deduplicated recognized artifact inventory from `get_project_structure`, without its resolved root path. The distinction is intentional: `get_project_overview` answers what engineering elements exist for subsequent navigation, whereas `get_project_structure` inventories their recognized physical representation. Neither is a complete project/schema representation or a generic filesystem browser.

The operation composes existing domain readers and propagates their `ToolError` failures; malformed inspected data fails the call rather than yielding a partial overview. It returns no POU source, variable declarations, data-type definitions, complete mappings, diagnostics, or arbitrary file content. The shallow overview discovers POU identities without parsing POU bodies; the other readers may parse detailed data internally. Reads are sequential, not an atomic project snapshot.

The agent can use POU names with `read_pou` and `list_variables`, then request `list_datatypes`, `list_global_variables`, `get_execution_configuration`, or `get_io_configuration` for relevant details. Subsequent `update_pou` and `compile_project` calls remain explicit agent decisions. The overview performs no writes or compilation and keeps no active project or cache.

With `native_model=true`, the overview uses the pinned Editor parser and in-memory store instead of the shallow reader composition. It rejects incomplete models and changed or oversized snapshots, includes recognized HMI artifacts, and does not write or compile the project. See [native model inspection](native-first.md#native-model-inspection).

## `get_project_structure`

Input:

- `project_path: str`

Returns:

- resolved project `path`;
- project `name`;
- project `type`;
- sorted list of recognized current-format project `files`.

Enumeration is fail-closed: a directory or file that cannot be inspected is a tool error naming the path, never a silent omission. Directory symlinks are not followed and file symlinks escaping the project root are excluded (see [`openplc-projects.md`](openplc-projects.md) for the full policy).

Historical JSON POU files are not included in the recognized POU layout. Use [`openplc-projects.md`](openplc-projects.md) for the supported structure.

## `list_pous`

Input:

- `project_path: str`

Returns the current-format Programs, Function Blocks, and Functions discovered from recognized POU source files. Each item contains:

- `name`;
- `type`;
- `language`;
- project-relative `path`;
- `body_kind` — `textual`, `hybrid`, or `graphical`;
- `documentation` — leading POU documentation comment, or `null`;
- `return_type` — Function return type, or `null`;
- `analysis_completeness` — `complete`, `partial`, or `unsupported`;
- `analysis_limitations` — structured-inspection limitations for this POU.

Historical JSON-only POUs are not supported. Physical identities remain visible even if structured inspection fails. Header and documentation projection uses the pinned native parser on losslessly isolated source segments. See [`openplc-projects.md`](openplc-projects.md) for language mapping and discovery behavior.

## `get_supported_languages`

Input: none.

Returns the pinned OpenPLC language/capability matrix without requiring a project path:

- `upstream` — repository, commit `cc4b3bf874628deae0cdf71bc1ac20ec18ee342a`, version `4.4.0`;
- `validation_target` — `OpenPLC Runtime v4`;
- `languages` — one entry per language id (`st`, `il`, `ld`, `fbd`, `python`, `cpp`, `sfc`) with display name, body kind, file extensions, legal POU kinds, native recognition/loading/saving/editing/compilation/runtime states, MCP inspection/mutation states, CLI create support, targets, compilation notes, runtime qualification (`NOT_YET_QUALIFIED`), unsupported reasons, and evidence paths;
- `graphical_vocabulary` — LD and FBD node kinds, variants, ports, required metadata, connection rules, and evidence;
- `notes` — pipeline and mutation boundaries.

SFC is classified as a recognized upstream identifier that is **not** a supported current-format POU body (no mapped extension, serializer throws, editor stub, compile rejects real SFC). Do not invent a speculative `.sfc` format.

Runtime behavioral qualification for this offline feature is `NOT_YET_QUALIFIED`.

## `list_datatypes`

Input:

- `project_path: str`.

Returns only project-defined data types persisted in the current OpenPLC format under `datatypes/**/*.dt`, sorted by name.

Enumeration:

```json
{
  "name": "OperatingMode",
  "kind": "enumerated",
  "values": ["Auto", "Manual", "Maintenance"],
  "initial_value": "Auto"
}
```

Structure:

```json
{
  "name": "MotorStatus",
  "kind": "structure",
  "fields": [
    {
      "name": "speed",
      "type": "REAL",
      "initial_value": "0.0",
      "documentation": "Current motor speed"
    }
  ]
}
```

Array:

```json
{
  "name": "TemperatureBuffer",
  "kind": "array",
  "base_type": "REAL",
  "dimensions": ["0..99"],
  "initial_value": null
}
```

Declared field types and initial values remain strings. Inline array fields therefore remain domain-readable declarations such as `ARRAY [0..9] OF REAL`; IEC literals are not evaluated. Multidimensional array bounds are returned independently.

Each `.dt` file must contain exactly one supported `TYPE ... END_TYPE` declaration, and its declared type name must match the file name case-insensitively. Malformed or unsupported definitions raise a tool error; the MCP does not silently skip a bad type and return a partial project view.

Embedded historical `project.json.data.dataTypes` definitions are not parsed. If they are the only data-type representation, the tool reports an unsupported OpenPLC project format.

The tool intentionally does not provide built-in IEC type listing, library data-type discovery, modification, recursive resolution, dependency graphs, semantic reference validation, or a complete IEC 61131-3 grammar.

## `get_execution_configuration`

Input:

- `project_path: str`.

Returns the configured execution model from `data.configuration.resource`:

```json
{
  "tasks": [
    {
      "name": "MainTask",
      "triggering": "Cyclic",
      "interval": "T#20ms",
      "priority": 0
    }
  ],
  "program_instances": [
    {
      "name": "MainInstance",
      "task": "MainTask",
      "program": "main"
    }
  ]
}
```

For a `Cyclic` Task, `interval` preserves the stored IEC `TIME` string exactly. For an `Interrupt` Task, the MCP returns `interval: null` rather than presenting the stored interval as cyclic timing.

Each Program Instance contains its name, Task reference, and Program reference exactly as stored. The MCP does not independently validate those references or evaluate IEC time literals.

Task and Program Instance objects are validated using the pinned native schemas, with the public integer priority requirement. A project with no execution configuration returns empty lists. Malformed current-format Task or Program Instance structures are MCP tool errors. The historical `data.configurations` representation is unsupported.

This tool reports the configured project model, not live runtime execution state.

## `get_io_configuration`

Input:

- `project_path: str`.

Returns the currently selected device board and only that board's current-format local pin mapping:

```json
{
  "device_board": "Arduino Uno",
  "io_points": [
    {
      "pin": "2",
      "pin_type": "digitalInput",
      "address": "%IX0.0",
      "alias": "StartButton"
    },
    {
      "pin": "13",
      "pin_type": "digitalOutput",
      "address": "%QX0.0",
      "alias": null
    }
  ]
}
```

The authoritative current-format sources are `devices/configuration.json` for `deviceBoard` and the per-board object in `devices/pin-mapping.json` for `DevicePin` mappings. The pinned native board and pin schemas validate stored values, including inactive mappings. Inactive board entries are not returned.

Each I/O point contains only:

- `pin` — physical pin identifier as stored;
- `pin_type` — `digitalInput`, `digitalOutput`, `analogInput`, or `analogOutput`;
- `address` — IEC address string as stored, without grammar revalidation or normalization;
- `alias` — stored alias, or `null` when the optional alias is absent.

Stored I/O point order is preserved. A missing pin-mapping file, an empty mapping, or an active board with no mapping returns an empty `io_points` list. When `devices/configuration.json` is absent, the tool follows the current OpenPLC default board, `OpenPLC Simulator`.

Malformed device JSON, invalid current-format structures, or malformed pin entries are tool errors. The MCP validates the complete per-board mapping file before returning the active subset, so malformed inactive-board data is not silently ignored. The historical flat pin array and legacy pin `name` field are intentionally unsupported rather than migrated.

The operation is available only for `plc-project` projects. It does not inspect PLC variables, resolve variable-to-alias references, inspect POU source, return communication settings, expose `vendorScreenData`, inspect remote devices or protocol configuration, or report live runtime I/O state. Vendor-specific VPP configuration remains outside this stable `DevicePin` contract.

## `read_pou`

Input:

- `project_path: str`;
- `pou_name: str`.

Returns one current-format POU source with:

- `name`;
- `type`;
- `language`;
- project-relative `path`;
- `content` exactly as read from the selected UTF-8 source file;
- `content_hash`, an exact-byte SHA-256 token of the persisted file;
- `body_kind` — `textual` (`st`/`il`), `hybrid` (`python`/`cpp`), or `graphical` (`ld`/`fbd`);
- `documentation` — leading documentation comment, or `null`;
- `return_type` — Function return type, or `null`;
- `body_text` — body region after declarations for textual/hybrid bodies, or the JSON body text for graphical bodies before domain extraction;
- `graph` — for `ld`/`fbd`, a domain graph of rungs/nodes/edges with stable ids, kinds, variants, labels, block types, instance names, pins, and ports; `null` otherwise;
- `analysis_completeness` — `complete`, `partial`, or `unsupported`;
- `analysis_limitations` — explicit limits of structured inspection for this POU.

The caller identifies the POU by name rather than by filesystem path. Only the selected POU source is read; unrelated POU bodies are not parsed. An empty `pou_name`, an unknown POU name, or an unreadable source file is exposed as an MCP tool error. Inspection performs no modification of POU content.

The `content` and `content_hash` are derived from the same exact persisted bytes with no newline normalization, so the pair always describes one consistent version. The hash is the optimistic-concurrency token required by [`update_pou`](#update_pou). Unknown upstream fields inside graphical JSON remain preserved in `content` and are never rewritten during inspection.

Python and C++ bodies are returned as text; dynamic host-language references are not semantically resolved and are reported as partial/unsupported rather than complete.

## `create_pou`

D4 draft; not yet fully qualified. Required: `project_path`, `pou_name`, `pou_type` (program/function/function-block), `language`, `expected_absent: true`. Optional: `declarations_text` (complete IEC declaration blocks), `body_text`, `return_type` (required for Functions),  `documentation`, and `graph_spec` for LD/FBD.

ST and IL support all three kinds; Python and C++ support Function Blocks only. LD/FBD accept empty native bodies or a domain graph_spec; arbitrary raw graph JSON is rejected. Complete graphical authoring and lifecycle remain partial. See [graph-spec format](native-first.md#domain-graph-authoring). Use `read_pou` and `list_pous` for read-back. The result is `{"name":"Demo","content_hash":"sha256:..."}`.

The project must be inside `OPENPLC_MCP_WORKSPACE_ROOTS`. The server operator must configure `OPENPLC_MCP_LIBRARY_ROOTS` (absolute directories separated by the OS path separator) to the complete installed Editor library pool, including bundled archives and the user library directory. Name creation fails closed when the native archive pool is missing, malformed, or lacks a unique matching active library. The native collision rule also reserves the generated backing type of a named global variable list. Names collide case-insensitively across recognized artifacts, HMI, communication devices and EtherCAT slaves, derived types and `.stlib` symbols. The configured pool is rechecked before publishing. The operation rejects symlinks in the scanned engineering tree, stages and flushes the source, rechecks the inspected bytes, and publishes with a no-clobber hard link. No task assignment or compilation is implicit. This is not a cross-process transaction or full native namespace proof.

## `update_pou`

Required: `project_path`, `pou_name`, `expected_content_hash` from `read_pou`. Specify either `content` (complete ST source, existing contract) or at least one of `declarations_text`, `body_text`, `documentation`, `return_type` (Function only), or `graph_spec` (LD/FBD). Omitted fields are unchanged; empty documentation or declarations clear that field. Identity/category/language/path are immutable.

Selected field edits support ST/IL/Python/C++; graphical documentation is editable, and graph_spec replaces the complete graphical body (optionally with new declarations_text). It is mutually exclusive with raw body_text and content. Graphical interface edits without a replacement graph are refused. Host-language source is not executed. The source envelope is checked separately from explicit compilation. Legacy full-source updates continue to accept ST only.

All POU mutations require an authorized workspace root. Case-insensitive duplicate stems, stale hashes, symlink targets, invalid identities/envelopes and filesystem failures reject without replacement. Single-file publication is staged and atomically replaced; it is not synchronized with other processes or the Editor. See [POU update](openplc-projects.md#pou-update). Successful mutations invalidate cached diagnostics.

Returns `{"name":"Demo","content_hash":"sha256:..."}`. Use `read_pou` to confirm persisted content; use `compile_project` separately to check compiler validity.

## POU identity lifecycle (D3 draft)

All three tools require authorized workspace roots, an exact source hash from `read_pou`, and the complete server-configured native library pool. They do not operate on a raw caller-supplied path. Source/destination names are case-sensitive for selection and case-insensitive for collision checks.

### `duplicate_pou`

Arguments: `project_path`, `pou_name`, `new_name`, `expected_content_hash`, `expected_absent: true`. Copies the source into the canonical category directory, updates its declaration identity, and rewrites proven implicit Function return assignments (ST line/statement start, IL ST/STN) or a native graph's root identity. External references and the original source remain unchanged. Other self references are refused. Hybrid code is copied verbatim only when there is no explicit old-name token; dynamic self-reference equivalence is not qualified.

### `rename_pou`

Arguments: `project_path`, `pou_name`, `new_name`, `expected_content_hash`, `expected_absent: true`, optional `expected_reference_hashes` (mapping of affected engineering-relative file identities to exact SHA-256 revisions). If reference hashes are missing or stale, the error returns the required map without writing. Supported proven external rewrites include textual function calls, simple IEC function-block type declarations, Program Instance `program` bindings, and a narrow subset of direct project-function blocks in LD/FBD. Graphical edits require native scoped binding plus an independent complete exact-token scan and complete, unambiguous scalar pin associations. Unrelated bytes remain unchanged.

### `delete_pou`

Arguments: `project_path`, `pou_name`, `expected_content_hash`. Deletes only when the target-specific scan proves no incoming relevant references. No force or cascade option. Deletion of a referenced POU or opaque/incomplete relevant reference scan is rejected.

Rename and delete supplement the partial general reference index with a scan of all recognized native engineering bytes, including HMI and device data. The pinned Editor's LD rung and FBD rung comment fields are non-executable and remain unchanged; arbitrary graph fields and nodes are not granted that exception. A new identity occurring in other graph data blocks duplication and rename. Unclassified target occurrences, duplicate/legacy POU identities, unresolved graph references, ambiguous declarations, and nonempty dynamic host-language bodies in other POUs cause a blocking error with file/reason. This is a conservative static subset, not a general type checker or full native refactoring qualification. See the [lifecycle capability audit](pou-lifecycle-qualification.md).

All three return `name`, `content_hash` (null for deletion), and `affected_files` (path, before_hash, after_hash; null means absent). Transactions stage old/new bytes, write a persistent version-2 recovery record, recheck all scanned inputs and the library pool, publish one file at a time, and restore verified previous bytes on failure. There is no cross-process lock or multi-file atomic visibility. If rollback cannot be proved, the record blocks further unsafe operations. An operator must inspect the record's `changes` entries, compare current bytes to `before_base64`/`after_base64`, restore originals (null means remove only the transaction-created file), restore modes, verify all affected bytes, then remove the record; never overwrite unrelated external edits.

## `list_variables`

Input:

- `project_path: str`;
- `pou_name: str`.

Returns variables declared by the selected current-format POU source in declaration order. Each item contains:

```json
{
  "name": "Start",
  "class": "input",
  "type": "BOOL",
  "location": null,
  "initial_value": null,
  "documentation": null
}
```

Supported variable classes are:

| OpenPLC declaration block | MCP class |
| --- | --- |
| `VAR_INPUT` | `input` |
| `VAR_OUTPUT` | `output` |
| `VAR_IN_OUT` | `inOut` |
| `VAR_EXTERNAL` | `external` |
| `VAR_TEMP` | `temp` |
| `VAR_GLOBAL` | `global` |
| `VAR` | `local` |

The `type` field preserves the declared type as a domain-readable string such as `BOOL`, `TON`, or `ARRAY[0..9] OF INT`. Initial values remain declaration-level strings and are not evaluated. A declared `AT` binding is returned as `location`; absent location, initial value, or documentation is returned as `null`.

Only the selected POU source and its declaration section are read and parsed; body compilation errors do not prevent declaration inspection. A valid POU with no variable declarations returns an empty list. Empty or unknown POU names and malformed declarations that prevent reliable extraction are MCP tool errors. Historical JSON POU variable representations are not supported.

## `list_global_variables`

Input:

- `project_path: str`.

Returns the project's resource-level global variables stored under `data.configuration.resource.globalVariables` in stored order. Each item uses the same public variable representation as [`list_variables`](#list_variables):

```json
{
  "name": "EmergencyStop",
  "class": "global",
  "type": "BOOL",
  "location": "%IX0.0",
  "initial_value": null,
  "documentation": "Emergency stop input"
}
```

`class` is always `global` because the containing resource defines the scope. The declared type is read from the current OpenPLC structured type object's `value` field. Empty stored optional values are normalized to `null`.

The tool intentionally does not scan POUs for `VAR_GLOBAL` declarations and does not include named global variable lists (`globalVariableLists` / GVLs). Use [`list_symbols`](#list_symbols) for GVL discovery.

A project with no execution configuration or no `globalVariables` returns an empty list. The pinned native resource-variable schema validates each stored declaration; optional display fields are normalized for the existing MCP output. Structurally malformed current-format data is raised as an MCP tool error. Historical configuration and alternate variable representations are unsupported.

## `list_symbols`

Input:

- `project_path: str`;
- `kinds: list[str] | None` — optional subset of symbol kinds.

Returns recognized engineering symbols with `kind`, `name`, `qualified_name`, and `detail`, plus `completeness` and `limitations`.

Supported `kinds`:

| Kind | Source |
| --- | --- |
| `elementary_type` | Pinned strucpp IEC elementary type names |
| `data_type` | Project `datatypes/**/*.dt` |
| `global_variable_list` | `data.globalVariableLists` |
| `global_variable` | GVL members and resource `globalVariables` |
| `builtin_function` | Editor `keywords.builtinFunctions` names |
| `builtin_function_block` | Editor standard FB names (TON, CTU, …) |
| `library` | Opt-in `data.libraries` name/version refs |
| `task` | Execution Tasks |
| `program_instance` | Execution Program Instances |
| `io_alias` | Active-board I/O aliases |
| `communication_object` | Native server and remote-device models from canonical split JSON files (including OPC-UA node bindings and Modbus I/O points when present); existing embedded collections only when split files are absent |
| `pou` | Current-format POUs |

Built-in names use the pinned IEC registry and editor keyword table. Built-in callable entries include `detail.signatures` from native bundled `.stlib` archives and pin resolvers; keyword-only entries may have an empty signature list. Optional library references expose native callable signatures in `detail.pous` when a unique installed archive matches the declared name/version. Otherwise `detail.signatures` reports the explicit unconfigured, missing/ambiguous or unavailable status. If an exact-version archive is unique but several installed versions share its name, its available signature metadata includes a reason identifying the ambiguous active name. The scoped native opt-in selector does not imply compiler availability or unique symbol binding.

Unknown `kinds` values are tool errors. Result `completeness` is `partial` because optional library member signatures and dynamic host-language symbols remain partial.

## `find_references`

Input:

- `project_path: str`;
- `symbol_name: str` — simple or dotted qualified name (for example `Plant.SharedFlag` or `Main.Count`);
- `symbol_kind: str | None` — optional disambiguator when names collide; use `local_variable` for an explicit `POU.Variable` identity or `data_type_member` for `DataType.Member`;
- `direction: str` — `incoming` (default), `outgoing`, or `both`;
- `pou_name: str | None` — required for `outgoing`/`both`;
- `native_evidence: bool = false` — optionally add independent whole-project native evidence.

Direction semantics:

| Direction | Meaning |
| --- | --- |
| `incoming` | Sites in project POUs that mention the symbol. When `pou_name` is set, sites inside that POU are omitted. |
| `outgoing` | Sites inside `pou_name` that mention the symbol (requires `pou_name`). |
| `both` | Every site that mentions the symbol across the project, each site once (requires `pou_name` for API symmetry). |

Returns:

- `target` — name, resolved kind, resolution (`resolved` / `ambiguous` / `unresolved`), and candidate kinds;
- `direction`;
- `references` — sites with `pou_name`, `pou_language`, `kind` (`call`, `instantiate`, `type`, `read`, `write`, `qualified_read`, `qualified_write`, `graph_node`, `task_program`, `unresolved`, …), `line`/`column` or `node_id`/`rung_id`, `scope`, `resolution`, and `notes`;
- `completeness` — always `partial` for this conservative analysis;
- `limitations`.

Coordinates: `line` and `column` are **1-based against `read_pou().body_text`** (the extracted body region after declarations), not the full persisted file. Graphical sites use stable `node_id` / `rung_id` instead of line/column.

Analysis is comment- and string-aware for textual bodies and walks native LD/FBD domain graphs for graphical bodies. IEC identifier matching is case-insensitive. ST/IL assignment analysis distinguishes reads, writes, calls, named parameter associations, and multiline statements conservatively. LD contacts are reads; coils and FBD output/in-out variable nodes are writes; FBD input-variable nodes are reads; connector/continuation labels are not treated as engineering symbols. Ambiguous project names require `symbol_kind` for a resolved target. Local shadowing, unrelated qualified member names, unqualified access to GVL members, and identifier occurrences without a matching engineering role remain unresolved. Graphical variable bindings apply the same scope and identity checks as textual bindings. Python/C++ dynamic references are `unsupported`/`unresolved`, never proven complete. Unreadable or malformed POUs are listed in `limitations` rather than omitted silently.

By default, a separate scoped STruC++ projection confirms direct calls to unique project-defined Functions from ST Programs, Functions and simple Function Block bodies in an error-free ST source set with supported configuration context. It uses native AST and symbol tables, checks declaration identity and local scope, and maps persisted UTF-16 source positions to exact body-relative coordinates. Other plausible body matches retain their relation kind but use `resolution: unresolved` with a `Candidate:` note; ambiguous and unsupported sites keep their explicit statuses. `Confirmed:` notes identify qualified native call sites. Missing, malformed, mixed-language or unsupported externally configured source sets do not establish absence. Structural declaration and task relations are not compiler-availability claims. Static function rename still requires the separate exact-byte/revision and all-occurrence guards; an unqualified call is refused.

An explicit `POU.Variable` name scopes navigation to that POU's native declaration, including verified formal associations and terminal FB-member references in other POUs. Unqualified local names retain the project-symbol search behavior. A collision with a GVL-qualified or structure member identity is ambiguous unless disambiguated. Direct local FB instance calls now expose a resolved relationship to the project FB type, even when the type name does not occur in the body. The coordinates refer to the **instance token**, not an editable type token. Function Block rename keeps the independent exact declaration/token/revision proof; deletion refuses referenced FBs. Scoped simple variables in ST assignments and control conditions use the native AST and scope to confirm access roles. For qualified direct project functions and bare FB instance calls, STruC++'s pinned argument binder supplies positional/named formal direction: inputs read, explicit outputs write, and a bare `VAR_IN_OUT` actual produces both read and write sites at the same coordinate (potential access, not runtime execution). Formal labels are not local-variable reads or writes. Unqualified call arguments, unsupported access chains, references/pointers, inherited or method calls, program instances, unsupported library FBs and unsupported/malformed projects remain partial; no absence inference is permitted.

For ST-only projects with simple scalar resource globals and nonempty scalar GVLs, the private scoped analyzer reuses the Editor's native schema-to-build IR, GVL backing type and configuration emitters. Native generated externals are inserted only into the analysis buffer at verified persisted line boundaries. A resource-global access must bind through an exact native `VAR_EXTERNAL` declaration in a Program or Function Block and a unique configuration global; a GVL access must identify a unique generated backing struct/member and qualified external. The generated project model must validate the external. Simple contiguous `List.Member` positions map back to the stored body (other spacing is not promoted in this increment), and native confirmed read/write roles are shared with dependency navigation. The generated context is bounded to 1 MiB. Unsupported configuration shapes, complex initializers/locations, ambiguous roots, unsupported library contexts and other external engineering contexts remain partial; the analyzer does not claim full build reconstruction or runtime I/O binding.

Explicit installed callable queries use `LibraryName::CallableName` with optional `symbol_kind=library_function` or `library_function_block` (existing string arguments; no new public tool). Public library methods use `LibraryName::DeclaringFB.Method` with `symbol_kind=library_method`. The scoped analyzer captures a unique active archive by native name selection, validates its requested version and bytes, and includes the pinned bundled archive inventory through the native build selector. Unique registered native functions and simple bare FB instances produce exact persisted call sites and shared outgoing dependency edges. Actual parameter roles reuse the pinned native argument binder. Ambiguous names (including project/archive symbol collisions), bundled/explicit name overlaps, missing or changed archives, variadic library functions and complex FB paths remain incomplete. The selected archive payload is bounded to 3 MiB and bundled reads to 32 MiB; no library code is executed or linked. These semantic results do not prove build/runtime availability. The qualified callable identity is specific to reference/dependency navigation; `list_symbols` retains its existing archive-level signature metadata.

Selected archive FB inheritance uses the pinned native FB lineage and instance signature helpers. An inherited instance call is qualified only if every ancestor resolves to a unique native declaration in the verified selected archive set, with no incomplete lineage or interface dispatch. Public nonabstract methods with complete exported member inventories resolve to their nearest native declaring block, including overrides. Direct local receivers and compiler-annotated, verified fixed-size array/member receivers qualify method calls at the root token. Method actuals reuse the native binder and default/required rules; interface dispatch, incomplete lineage, pointers, chaining and opaque methods stay partial. Project-authored extended FB headers are not represented in the pinned Editor's save/build model; arbitrary nested FB body calls lack a verified native instance signature. These remain unsupported rather than broadening the persistence or mutation grammar.

For mixed ST/LD/FBD projects, the native Editor's graphical POU parser, flow schemas and ST signature serializer provide verified graphical declaration stubs for STruC++ analysis of persisted ST bodies. ST callers can resolve graphical POU and formal declarations; synthetic stub positions are never exposed as persisted body coordinates. The native Editor variable-reference helper, unique scoped compiler declaration and persisted node/type checks qualify potential local scalar reads/writes at LD contacts/coils and FBD input/output nodes. Concrete graphical block navigation also reuses native FB pins, the compiler's declared parameter identities, verified local instance scope and native variable impact. Project functions/FBs and unique bundled/selected FB declarations qualify graph calls when the entire cached scalar signature matches. Project formal inputs/outputs qualify potential transfers at LD rail or explicit connected-variable associations and direct FBD variable wires; LD actuals use the native connection index, FBD actuals retain their variable node. The synthetic function OUT pin is a return value, not a local declaration. Node/rung coordinates and forward/reverse dependency edges share the same verified snapshot. Generic/extensible blocks, control-pin variants, in-out pins, inherited graphical signatures, complex member/array expressions, non-direct FBD endpoints, complex graphical globals/GVLs and graph execution remain partial. No graphical navigation evidence permits raw graph mutation.

Resource-global graphical accesses require a persisted matching VAR_EXTERNAL and native configuration identity. Qualified GVL member references reuse the Editor's schema-to-IR lowering on the original LD/FBD body, including native generated externals, verified backing struct/member and native variable impact. Direct LD/FBD nodes and concrete LD connected variables/FBD wire endpoints reuse the same global proof; GVL members report qualified read/write roles at persisted node/rung anchors. Missing or shadowed externals, stale types, constant writes and input-address writes are not promoted. Mixed-language ST body coordinates are preserved; generated graphical stub positions are never exposed. Complex aggregate paths, graphical in-out associations and execution semantics remain partial.

For scoped ST navigation, fixed-size local array element FB calls use the native array shape and element access resolvers, with verified root declaration and rank. Index expressions are read dependencies where their native integer binding is known. Non-reference project struct members, fixed-size array elements and simple project FB pins can qualify potential access to the owning local declaration using native member/array access helpers. A root access does not imply access to every member or identify a runtime element. Aliases, variable-length arrays, reference/pointer paths and unsupported method receivers remain incomplete. Instance-call coordinates still denote the persisted root token, never an editable FB type token.

Cross-POU formal navigation uses the pinned argument binder's actual slot and native callee declaration identity. Named associations identify the persisted formal label; positional associations identify the verified callee/instance token. Inputs represent potential writes to the formal, outputs potential reads, and in-out associations both. This is separate from the caller actual's own access role. For supported terminal fields, `DataType.Member` and `FBType.Pin` queries navigate to the native member declaration; the coordinates identify the persisted owning path root because native access steps lack separate field spans. Only the terminal member is qualified, not every intermediate aggregate or a particular runtime instance. These finer-grained relationships are reference navigation, not edit spans; `get_dependencies` retains its existing POU/type-level dependency granularity.

For supported error-free ST sources, native datatype declaration identities are matched to unique physical `.dt` files using STruC++ AST and symbol tables. `find_references` and `get_dependencies` expose the same declaration-level type site (including inline array element types and Function return signatures), with null body coordinates; these are not editable token spans. Complex reference types and datatype-to-datatype impact remain outside this projection; structural declaration dependencies remain independently available.

When requested, `native_evidence` contains native Editor search candidates, data-type/GVL impact and STruC++ analysis for self-contained ST sources. Native AST locations are 1-based in persisted files (not body-relative). This evidence is independently scoped to the entire native snapshot; AST name matches and type annotations are not binding proof. Analysis errors suppress AST references; unsupported configurations are explicit. See [native model inspection](native-first.md#native-model-inspection).

For `POU.Variable`, Editor search uses the variable segment and reports it as `search_query`; the search remains whole-project and can include unrelated names. `variable_impact` uses the Editor's variable impact helper for uniquely identified local declarations and resource globals. Its references are candidates: the Editor's textual scan includes comments and strings, and its global scan only covers POUs with matching external declarations. Qualified GVL members are not covered by this variable-impact projection. Counts can be truncated and do not prove absence, binding, execution, or safe edits. When scoped semantic evidence is available, both native projections use the same captured bytes; the snapshot is checked again after inspection.

## `get_dependencies`

Input:

- `project_path: str`;
- `pou_name: str`.

Returns `root`, outbound `dependencies`, inbound `reverse_dependencies`, `completeness` (`partial`), and `limitations`. Each edge carries `source`, `target`, `kind`, and a `site` in the same shape as `find_references`.

Outbound and reverse edges use the same resolution rules. Qualified direct function and FB instance calls, native global/GVL accesses, and structural type/task relations use `resolved`; plausible body relationships that lack native binding proof remain navigable as `unresolved` candidates. An empty partial result is not proof of absence. Python and C++ lexical occurrences are never promoted to proven dependencies in either direction. Reverse edges for a POU use the same body and IEC declaration analysis as outbound edges and require `call` / `instantiate` / `type` / `task_program` kinds. A same-named local variable or an ordinary identifier read is not a proven callable dependency. Structural declarations can establish a type dependency independently of the body language. Task/Program Instance bindings appear as `task_program` edges. Library internals are not expanded.

## `search_symbols`

Input:

- `project_path: str`;
- `query: str`;
- `kinds: list[str] | None`;
- `case_sensitive: bool` (default `false`).

Returns symbol-name matches (`kind`, `name`, `qualified_name`, `detail`) plus completeness and limitations. This is a symbol-name search, not a free-text source grep.

## `validate_project`

Input:

- `project_path: str`
- `native_model: bool = false`

Returns a successful shallow validation result plus the metadata revision required by `update_project_metadata`: SHA-256 of exact `project.json` bytes for PLC projects; for libraries with a manifest, a length-framed SHA-256 of both metadata files.

```json
{
  "valid": true,
  "name": "Example",
  "type": "plc-project",
  "warnings": [],
  "content_hash": "sha256:..."
}
```

Unrecoverable local precondition failures are MCP tool errors rather than `{ "valid": false }` results.

By default the tool intentionally validates only the minimum metadata needed by the MCP. Native-model mode loads a bounded native snapshot; parser warnings yield `valid: false` and unsupported artifacts or unsafe filesystem states yield tool errors. The revision remains the metadata hash, not a whole-project hash. Current supported project types are `plc-project` and `plc-library`; historical project type aliases are unsupported. The tool does not perform compiler-level or runtime-level validation.

## `compile_project`

Input:

- `project_path: str`

After resolving and validating the project path, the implementation runs:

```text
openplc-cli compile <resolved-project-path> --json
```

It returns:

- `success`: whether the CLI exited with status `0`;
- `exit_code`: the CLI exit code;
- `output`: parsed JSON from CLI `stdout`, or `null` when `stdout` is empty.

The command must be available as `openplc-cli` on `PATH`; the executable is resolved through PATH extensions (so the Windows `openplc-cli.cmd` shim is executable), and the process is bounded by a 300-second timeout. A missing executable, an OS error while starting the process, a compilation that exceeds the timeout, or non-JSON non-empty `stdout` is exposed as an MCP tool error.

The timeout defaults to 300 seconds and can be overridden for the server process with the `OPENPLC_MCP_COMPILE_TIMEOUT_SECONDS` environment variable (a positive integer; any other value is an MCP tool error). The tool runs the CLI in a worker thread and can be interrupted: when the timeout fires, when the client sends a `notifications/cancelled` for the in-flight request, or when the client disconnects, the CLI process **and all of its descendants** are terminated promptly (process-group kill on POSIX, where the group id is captured at spawn time so descendants of an already-exited CLI are still reached; `taskkill /T` on Windows), not left running until the timeout. Cleanup itself is bounded — the child is reaped with a grace period instead of waiting on pipe EOF, which a stuck descendant could delay indefinitely — and the abandoned attempt drops the project's previous diagnostics. After a cancelled or timed-out call the server remains usable on the same connection.

Practical limits, kept honest with what the tests establish: a descendant that deliberately starts its own session/process group escapes the POSIX group kill; on Windows — outside the supported qualification baseline — `taskkill /T` cannot reach descendants once the direct CLI process has already exited; and descendants the CLI itself leaves behind after a *successful* exit are not cleaned up.

Concurrency: compilations and [`update_pou`](#update_pou) calls targeting the **same** resolved project are serialized (the later operation waits; there is no queue, scheduler, or rejection). The wait itself is cancellable: a `compile_project` request cancelled or disconnected while still waiting for the lock stops waiting immediately, never starts a compilation of its own, and disturbs neither the running operation nor its diagnostics. This makes diagnostics ownership deterministic — the latest completed compilation owns the stored diagnostics, and a physical POU replacement can never interleave with a compilation. Read-only tools and operations on different projects run concurrently.

Non-empty lines from CLI `stderr` are captured as diagnostics for [`get_diagnostics`](#get_diagnostics), except known-benign Electron platform-log lines — non-fatal Chromium-format lines (`[pid:date/time:LEVEL:source(line)]`) from the observed D-Bus chatter sources `bus.cc` and `object_proxy.cc` — and the editor's user-data scaffolding notices (`File already exists at ...` / `Skipping creation.`). Chromium lines from unknown sources and every `FATAL` line are preserved.

## `get_diagnostics`

Input:

- `project_path: str`

Returns the `stderr` lines captured from the project's most recent `compile_project` call observed by this server process, with Electron platform-log and scaffolding noise excluded (see [`compile_project`](#compile_project)).

Diagnostics are process-local and describe the **most recent compilation attempt this server observed**, not a live view of the project's compiled state:

- they are stored in memory, keyed by the resolved project path, so equivalent relative and absolute paths share one entry and different projects are independent;
- they are not persisted across server restarts — a restarted server has no stored diagnostics;
- the MCP does not watch the filesystem: sources edited outside `update_pou` (for example in the OpenPLC Editor or another tool) do not invalidate stored lines, because the guarantee is bounded to the mutating operations the server itself performs;
- calling this tool when no diagnostics are stored raises an MCP tool error.

An executed compilation with no `stderr` produces an empty list. A compilation whose non-empty `stdout` is not valid JSON is still an executed attempt: its `stderr` lines are stored as the current diagnostics even though the call itself raises an MCP tool error.

Diagnostic lifetime:

| Event | Stored diagnostics afterwards |
| --- | --- |
| No compilation observed yet for the project | none — `get_diagnostics` raises |
| Compilation finishes (any exit code, empty or valid `stdout`) | replaced by that attempt's filtered `stderr` (possibly an empty list) |
| Compilation finishes with invalid non-empty `stdout` | replaced by that attempt's filtered `stderr`; the call raises |
| `update_pou` physically replaces the persisted bytes | dropped |
| `update_pou` byte-identical no-op, or any update rejected before the replacement | unchanged |
| Attempt produces no new result — missing CLI, process start failure, invalid timeout configuration, timeout, cancellation, or disconnection | dropped |
| Server process restarts | dropped (process-local) |

Because `compile_project` and `update_pou` are serialized per resolved project, a late-finishing compilation can never repopulate diagnostics after a later invalidation: the only stored lines come from the latest serialized attempt.


## `create_project`

Input:

- `name: str` — project directory and metadata name (1–64 characters, letters/digits/`._-`, must not start with `.`/`-` or include path separators);
- `path: str` — existing parent directory under an authorized workspace root;
- `project_type: str` — `plc-project` (default) or `plc-library`;
- `language: str` — `st` (default), `il`, `ld`, `sfc`, or `fbd` (CLI create language for the default POU on PLC projects);
- `time_interval: str` — IEC duration for the default task interval, default `T#20ms`.

Creates `path/name` through the official `openplc-cli create` path. The destination must not already exist. `OPENPLC_MCP_WORKSPACE_ROOTS` must authorize `path`. Returns `name`, `type`, and resolved `path`. Compilation is not triggered. A failed create removes only the destination directory that create itself created.

## `update_project_metadata`

Input:

- `project_path: str`;
- `expected_content_hash: str` — metadata revision from `validate_project` (includes `library.json` for libraries);
- `name: str | None` — updates `meta.name`;
- `version: str | None` — updates `library.json.version` (`plc-library` only);
- `description: str | None` — updates `library.json.description` (`plc-library` only).

At least one field is required. The project must be under an authorized workspace root. Stale hashes are rejected without mutation. Changed files and their original bytes are staged before replacement, with a persistent [recovery record](#metadata-recovery). A failed replacement restores earlier writes and verifies the old revision; rollback or record cleanup failure leaves the project blocked. This is serialized within one server process, not a crash-atomic multi-file transaction or synchronized Editor co-editing. Unknown metadata keys and non-target files are preserved. The project `type` is immutable. Returns updated identity and a fresh `content_hash`, plus `library` when a library manifest was updated.

## `clone_project`

Input:

- `project_path: str`;
- `path: str` — existing parent under an authorized workspace root;
- `name: str | None` — destination name (default: source name).

The source must resolve inside an authorized workspace root and must not require recovery. Copies recognized current-format engineering files only. `build/`, credentials, and unrecognized sidecar files are not copied. Libraries require a recognized `library.json`. Destination must not exist or be inside the source project. Returns the clone identity and relative file list.

## `export_project`

Input:

- `project_path: str`;
- `archive_path: str` — new ZIP path under an authorized workspace root.

The source must resolve inside an authorized workspace root and must not require recovery. Writes an MCP current-format project package: ZIP entries are project-relative recognized paths plus `.openplc-mcp-package.json` (`format` `openplc-engineering-mcp/project-package`, `version` `1`, `files` list). This is **not** an official OpenPLC archive, **not** PLCopen XML, and **not** a legacy converter. The archive destination must not exist. Libraries require a recognized `library.json`.

## `import_project`

Input:

- `archive_path: str`;
- `path: str` — existing parent under an authorized workspace root;
- `name: str | None` — destination name (default: package `meta.name`).

The archive source must resolve inside an authorized workspace root. Accepts only the MCP package format above. Rejects absolute or noncanonical paths, traversal, unrecognized files, duplicate or colliding paths, nonregular entries, oversized packages (including manifest bytes), missing `project.json`, libraries without `library.json`, manifest/content mismatches, and unsupported formats. Destination must not exist; failed imports remove the partial destination directory. Returns the imported identity and relative file list.

## Workspace roots

Lifecycle tools resolve sources and destinations under `OPENPLC_MCP_WORKSPACE_ROOTS` (`os.pathsep`-separated absolute paths). When unset, those operations fail with an explicit configuration error. Read-only inspection tools do not consult this policy. The prior ST-update and compile path policy is unchanged. See the [development contract](development-contract.md).

## Metadata recovery

Before publishing a metadata change, the server creates `.openplc-mcp-recovery.json` in the project root using exclusive creation, restrictive permissions (on POSIX), and a flushed original-byte record. The record contains the original revision and base64-encoded exact `project.json` and, for libraries, `library.json` bytes. It is not a native OpenPLC object, is never included in clones or packages, and may contain private metadata. Do not share it. A verified commit or successful rollback clears it. An interrupted or failed recovery may leave this file, including an incomplete record.

While it exists (even if malformed or a symlink), metadata changes, ST updates, compilation, cached diagnostics, clone and export fail with a recovery-required error. Read-only inspection remains available if the native files are readable; `validate_project` reports a warning, not a guarantee of consistency. Diagnostics are invalidated before metadata publication. A newly started server checks the same on-disk record.

A trusted local operator must stop concurrent MCP/Editor access, inspect the record and restore the original metadata bytes from its `original_bytes_base64` fields or a verified backup. Confirm that `validate_project` returns the recorded `expected_content_hash` after restoration, then remove the record explicitly on the host. For a partially written record, verify the project against a trusted backup before clearing it. Start a fresh compilation to replace old build results. No MCP tool clears the guard, and simply obtaining a new revision does not bypass it.

The record is a process-interruption and incomplete-rollback guard, not a power-loss-atomic journal or cross-process lock. External filesystem changes and other processes must be coordinated by the operator.

## Adding a tool

Before adding a new tool:

1. verify that the operation belongs inside the current scope;
2. confirm that the representation is part of the current OpenPLC Editor project format;
3. keep the public tool domain-oriented;
4. keep the MCP registration in `server.py` thin;
5. place OpenPLC-specific behavior in the smallest cohesive domain module;
6. test MCP contract behavior through the official MCP SDK client;
7. test domain behavior in the corresponding domain test module;
8. update this document when the public tool contract changes.

### D4 native parser availability

`list_variables` and `list_datatypes` delegate source parsing to the pinned
OpenPLC implementation. Dependent symbol/reference/overview operations also
require native parsing when they encounter declarations or custom types.
See [native bridge configuration](native-first.md#installation).
A native parser error is reported as a tool error; no alternate local grammar
is tried. Result schemas and read-only behavior remain unchanged.
