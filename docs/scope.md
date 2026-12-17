# Scope

## Current implementation

The project is an experimental MCP server for local OpenPLC engineering operations. [Release contract revision 1](release-contract.md) freezes the thirteen-tool research interface. The current development surface is the twenty-seven-tool [development contract D4 (draft)](development-contract.md), which builds on the incomplete D3 POU lifecycle. Neither document asserts that release qualification is complete.

Project, execution-configuration, physical-I/O, data-type, POU, variable, symbol, reference, and diagnostic inspection is read-only. Local write-capable operations are `create_pou`, `update_pou`, `duplicate_pou`, `rename_pou`, `delete_pou`, compilation, and the lifecycle tools (`create_project`, `update_project_metadata`, `clone_project`, `export_project`, `import_project`). Lifecycle source projects, import archives and destinations require authorized workspace roots. Metadata updates maintain a persistent recovery guard that blocks unsafe operations until a trusted operator recovers an incomplete transaction.

## Project format

The MCP supports only the **current OpenPLC Editor project format**.

Supported:

- current OpenPLC Editor projects;
- current POU source files under `pous/`;
- current `data.configuration` execution/resource representation;
- current `datatypes/*.dt` project-defined data types;
- current `devices/configuration.json` board selection;
- current per-board `devices/pin-mapping.json` local physical I/O mappings.

Intentionally unsupported:

- legacy OpenPLC project formats;
- historical JSON POU representations;
- historical project representations such as `data.configurations` and embedded `data.dataTypes` data-type definitions;
- historical flat pin-mapping arrays and legacy pin `name` fields;
- automatic migration or backward-compatibility parsing.

The MCP does not detect, convert, or normalize historical project versions. A legacy representation may be ignored when it is outside a tool's recognized current layout or rejected when it would otherwise make the result ambiguous.

## OpenPLC Editor compatibility

Revision 1 froze OpenPLC Editor/CLI at commit `f0bb418b9c3419e573dece4222558570f6a31378` (source version 4.2.12). Development contract D1 selects tag `v4.4.0` / commit `cc4b3bf874628deae0cdf71bc1ac20ec18ee342a` (source version 4.4.0); see [`development-contract.md`](development-contract.md) and `environment/validation.json`. It includes native POU files, `.dt` persistence, and the headless CLI required by the server. The [validation environment](validation-environment.md) defines how to install and verify that exact source revision.

Detailed project-format behavior remains in [OpenPLC projects](openplc-projects.md).

## Current boundary

The implementation currently covers:

- local current-format OpenPLC Editor project paths;
- basic `project.json` metadata preconditions;
- concise engineering overview and recognized physical project-file inspection;
- language/capability discovery and LD/FBD engineering vocabulary;
- configured execution Tasks and Program Instances;
- selected device board and active local `DevicePin` mapping inspection;
- project-defined data-type inspection from `datatypes/*.dt` files;
- POU discovery with structured identity fields;
- POU content reading with structured body/interface inspection (textual, hybrid, graphical);
- guarded POU creation, field editing and conservative identity lifecycle in the D4 draft, including a limited LD/FBD graph-spec subset;
- POU variable/interface discovery;
- resource-level global variable inspection;
- engineering symbol discovery (types, GVLs, globals, builtins, libraries, tasks, I/O, communication, POUs);
- conservative reference, dependency, and symbol-name navigation;
- CLI compilation;
- process-local compiler diagnostics;
- stdio MCP transport;
- official-CLI project/library creation under authorized roots;
- verified project metadata updates with optimistic concurrency;
- recognized-file clone, MCP package export, and MCP package import under authorized roots.

## Not implemented yet

The current server does not provide:

- complete graphical/dynamic reference refactoring, POU type conversion, or language conversion;
- arbitrary LD/FBD graph authoring or raw graphical JSON updates (the supported graph-spec subset is described in [native-first](native-first.md#domain-graph-authoring));
- project, execution, device, data-type, or resource-level configuration modification (except verified project/library metadata fields);
- data-type creation, modification, deletion, or recursive resolution;
- complete built-in IEC and OpenPLC library type and signature discovery (available native and archive information is partial);
- standalone variable creation or modification tools (POU-local declarations can change through complete ST POU replacement);
- project-wide free-text source search (symbol-name search only);
- SFC load/save/inspect/compile as a real current-format language (upstream stub);
- vendor-specific VPP configuration inspection or reinterpretation;
- communication configuration or protocol-specific device inspection beyond symbol indexing of stored objects;
- remote-device inspection beyond symbol indexing;
- deployment or upload;
- project deletion;
- named GVL mutation (read-only discovery only);
- controller start/stop;
- runtime or debug sessions;
- live runtime execution or I/O state;
- runtime variable reads;
- variable forcing or releasing;
- complete IEC type checking or full semantic dependency proof;
- authentication;
- HTTP transport.

These capabilities are outside the frozen research-release scope. A later scope revision may add them when a concrete requirement exists and the smallest useful domain-level contract can be defined.

## Architectural non-goals

The MCP should not become:

- a generic filesystem API;
- a generic shell execution API;
- a duplicate implementation of the OpenPLC project schema;
- a project-format migration or compatibility layer;
- a complete IEC 61131-3 parser;
- a replacement for the OpenPLC Editor, CLI, compiler, or runtime;
- a framework of abstractions created only for possible future features.

## Expansion rule

Changing the public tool set, supported project representation, or mutation boundary requires an explicit revision of the active contract ([development contract](development-contract.md) for D1+ work; [release contract](release-contract.md) remains frozen at revision 1). Compatible fixes and validation work within that boundary do not expand the scope.

Before adding a capability, ask:

1. Is this required by a real engineering workflow or experiment?
2. Can the operation be expressed as a PLC engineering concept rather than a low-level implementation detail?
3. Can existing OpenPLC behavior remain authoritative?
4. Can it be implemented without adding unnecessary layers?
5. Is it required to correctly support a project created by the current OpenPLC Editor?

If the answer is not clear, keep the current boundary unchanged.
