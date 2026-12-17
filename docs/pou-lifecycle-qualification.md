# POU lifecycle capability audit

This matrix concerns the D4 development surface with the pinned Editor 4.4.0
(`cc4b3bf874628deae0cdf71bc1ac20ec18ee342a`). It does not declare a release or
runtime qualification. **Qualified** means a specifically described case has a
native persistence and compile test; **partial** means a bounded implementation
exists but the general case is not qualified; **blocked** means it is refused
for safety; **unsupported** means no public operation is provided. Test results
are environment-specific and must be recorded with each run.

| Operation | ST | LD | FBD |
| --- | --- | --- | --- |
| Create | Partial: native canonical source; bodies still need compilation | Partial: empty or supported serial graph spec | Partial: empty or supported acyclic graph spec |
| Update | Partial: full-source ST or selected fields; compiler check is separate | Partial: documentation or complete supported graph replacement; declaration edits require a graph spec | Partial: documentation or complete supported graph replacement; declaration edits require a graph spec |
| Duplicate | Partial: identity and proven simple Function return assignments | Partial: graph root identity; other self references blocked | Partial: graph root identity; other self references blocked |
| Rename | Partial: proven calls, simple FB declarations and program instance bindings | Partial: root identity and proven direct function blocks with complete scalar pin associations | Partial: root identity and proven direct function blocks with complete scalar pin associations |
| Delete | Partial: only after conservative target-specific absence checks | Partial: only after conservative target-specific absence checks | Partial: only after conservative target-specific absence checks |

The focused ST function create, edit, duplicate, referenced rename and delete
workflow is covered by `test_lifecycle_native.py`. The LD and FBD timer graph
create/update compile probes are in `test_graph_authoring.py`; the isolated
graphical FB create/update/duplicate/rename/delete workflow is in
`test_lifecycle_native.py`. These are **qualified only for the cases and host
on which their real pinned CLI tests pass**; a skipped test, synthetic compiler,
or a successful bridge-only installation is not that evidence.

| Case | Status | Boundary |
| --- | --- | --- |
| ST function create, edit, duplicate, referenced rename and delete | Qualified for the tested fixture | Real pinned CLI compilation; other signatures and reference forms remain partial. |
| LD/FBD timer graph creation and replacement | Qualified for the tested fixtures | Real pinned CLI compilation; does not qualify arbitrary networks or execution. |
| LD/FBD isolated FB lifecycle | Qualified for the tested fixtures | Real pinned CLI compilation and reopen; does not qualify references to the graph from other POUs. |
| LD/FBD rung comments containing either identity | Partial | Exact native rung comment paths are retained verbatim; other strings and unknown fields still require classification. |
| Rename of a direct project-function block in LD/FBD | Partial | Native scoped binding and exact JSON paths are checked independently; each scalar pin must have exactly one verified association. Native tests cover an ST function called from LD and FBD. |
| LD/FBD function-block instances, ambiguous blocks or deletion of referenced POUs | Blocked | Navigation, search and impact candidates do not prove an editable reference or absence. |
| Arbitrary graphical authoring or raw JSON body updates | Unsupported | Only the documented domain graph specs are accepted. |
| General graphical, dynamic or cross-language reference refactoring | Blocked | Exact binding and replacement proof are not complete. |
| Runtime execution and controller deployment | Unsupported | Compilation to the pinned Runtime v4 target is compile-only. |

New identities require a complete trusted library pool and authorized workspace.
Each operation checks exact revisions; multi-file mutations stage and recheck
the engineering snapshot, with rollback and a persistent recovery guard.
The transaction tests inject failures and check exact bytes, but multi-file
publication is not externally atomic and there is no cross-process lock.
Editor search and impact outputs are navigation evidence, not mutation authority.
For supported graph vocabulary and limits, see [native-first](native-first.md).

For graphical function renames the entire engineering snapshot must match the
native semantic analysis. Every old-name occurrence outside rung comments must
be the exact `data.variant.name` token of a uniquely identified project-function
block. The resolved physical callee, rung and node identities, cached scalar
signature, and one verified connection per pin are checked before planning an
edit. Other occurrences, incomplete bindings, unsupported calls, multiple pin
connections, name capture and stale references fail closed. Function-block
instances and deletion of referenced POUs are not enabled by this increment.

## Stage 6 development evidence

On 2026-12-17, the pinned Editor and CLI, CPython 3.12.14 and the Runtime v4
compile target were exercised on Debian 13 x86-64. The CLI smoke test passed;
the new LD/FBD lifecycle test passed with both MCP read-back and the native
project model after reopening; both timer graph compile probes passed. Run:

```sh
uv run pytest -q tests/test_lifecycle_native.py::test_native_graphical_pou_lifecycle_compiles_and_reopens \
  tests/test_graph_authoring.py::test_public_native_timer_graph_compiles
```

Set up the pinned CLI, bridge, library roots and workspace as described in
[validation-environment.md](validation-environment.md). Debian is not the
Ubuntu 24.04 release qualification host, and no controller behavior or
release qualification follows from these compile-only results.

## Stage 6.1 development evidence

The focused `test_native_graphical_function_rename_compiles_and_reopens`
creates a real CLI project for each graphical language, compiles a configured
program using a project ST function, renames the function and graphical block,
reloads the native project model, and compiles again. It passed on Debian 13
x86-64 with the pinned Editor, CLI and Runtime v4 compile target. The test is
also included in the clean-install native qualification workflow; the workflow
result and host must be checked for each run. These compile-only cases do not
qualify function-block instances, general graphical refactoring or execution.
