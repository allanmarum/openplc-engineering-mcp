/* Read-only native project model projection. No user paths or device connections. */
'use strict'

const { isDeepStrictEqual } = require('node:util')
const { inspectPouHeader, projectVariable, projectDatatype } = require('./native_inspection.cjs')
const { libraryReferences, projectCallableSignatures } = require('./native_catalog.cjs')
const { inspectExecution, inspectGlobals, inspectGvls, inspectIO, projectCommunication } = require('./native_configuration.cjs')
const { prepareContext, validateContext, bindGlobal } = require('./native_semantic_context.cjs')
const {
  prepareLibraries, qualifyLibrarySymbols, qualifiedLibraryLineage, qualifyLibraryMethods,
} = require('./native_semantic_libraries.cjs')
const { createAccessResolver } = require('./native_semantic_access.cjs')
const { prepareGraphs, directVariableBindings, createGraphGlobalResolver, directGlobalBindings } =
  require('./native_semantic_graph.cjs')
const { blockBindings, graphProjectInterfaces } = require('./native_semantic_graph_blocks.cjs')

// Use the pinned analyzer on the exact persisted ST source set. Keep the
// existing persisted-file coordinate convention separate from MCP body sites.
function analyzeSources(upstream, raw, context = null, libraries = [], stubs = new Map()) {
  const sources = [...raw.dataTypeFiles, ...raw.pouFiles]
  const locations = []
  let line = 1
  const source = sources.map(file => {
    let text = (stubs.get(file.relativePath) ?? file.content).replace(/\r\n/g, '\n')
    let insertedAt = 0, insertedLines = 0
    const extra = context?.prefixByPath.get(file.relativePath)
    if (extra) {
      const prefix = extra.prefix.replace(/\r\n/g, '\n')
      if (!text.startsWith(prefix)) throw new Error('Persisted declaration boundary differs from native input')
      // Split only at a physical line boundary. Never normalize/reindent the
      // stored body beyond the existing CRLF -> LF analyzer convention.
      let at = prefix.length
      if (!prefix.endsWith('\n')) {
        const end = text.indexOf('\n', at)
        if (end < 0 || text.slice(at, end).trim()) throw new Error('Unsupported declaration/body boundary')
        at = end + 1
      }
      insertedAt = text.slice(0, at).split('\n').length
      insertedLines = extra.text.split('\n').length - 1
      text = text.slice(0, at) + extra.text + text.slice(at)
    }
    const lines = text.split('\n').length
    locations.push({ path: file.relativePath, first: line, last: line + lines - 1, insertedAt, insertedLines })
    line += lines
    return text
  })
  // Generated TYPE and CONFIGURATION positions have no persisted POU
  // coordinate and are intentionally excluded from navigation.
  if (context) source.push(context.generatedTypes, context.generatedConfig)
  const compiler = upstream('strucpp')
  const result = compiler.analyze(source.join('\n'), libraries.length ? { libraries } : {})
  const locate = span => {
    if (!span) return null
    const location = locations.find(f => span.startLine >= f.first && span.startLine <= f.last)
    if (!location) return null
    let localLine = span.startLine - location.first + 1
    if (location.insertedLines && localLine >= location.insertedAt) {
      if (localLine < location.insertedAt + location.insertedLines) return null
      localLine -= location.insertedLines
    }
    return { path: location.path, line: localLine, column: span.startCol }
  }
  return { compiler, result, locate }
}

// This is intentionally a scoped proof, not an emulation of the Editor's build
// pipeline. The same verified byte snapshot/persisted envelopes are used by
// the full project model. Sparse projects may have no resource configuration.
function inspectCallBindings(upstream, request) {
  const { raw, expected, type, libraryArchives = [] } = JSON.parse(request.source)
  const unsupported = reason => ({ status: 'unsupported', reason, bindings: [] })
  if (type !== 'plc-project' || !expected.length ||
      expected.some(p => !['st', 'ld', 'fbd'].includes(p.language))) {
    return unsupported('Scoped semantic qualification requires ST, LD or FBD PLC project sources')
  }
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value)
  const stored = JSON.parse(raw.projectJson)
  const data = stored.data === undefined ? {} : stored.data
  if (!object(data)) return unsupported('Invalid project data')
  const config = data.configuration === undefined ? {} : data.configuration
  if (!object(config)) return unsupported('Invalid resource configuration')
  const resource = config.resource === undefined ? {} : config.resource
  if (!object(resource)) return unsupported('Invalid resource configuration')
  const schemas = upstream('./src/backend/shared/types/PLC/open-plc')
  const refs = libraryReferences(upstream, data.libraries === undefined ? [] : data.libraries)
  if (raw.serverFiles.length || raw.remoteDeviceFiles.length || raw.hmiFiles.length ||
      [data.servers, data.remoteDevices].some(value => value !== undefined &&
        (!Array.isArray(value) || value.length))) {
    return unsupported('External engineering context is not reconstructed by this scoped analyzer')
  }
  const mixed = expected.some(p => p.language !== 'st')
  const graphContext = mixed ? prepareGraphs(upstream, raw, expected) : { stubs: new Map(), models: new Map() }
  // Give the native schema adapter the original graph body, not the opaque
  // signature stub. Only its generated externals enter the analysis source.
  const context = prepareContext(upstream, schemas, resource,
    data.globalVariableLists === undefined ? [] : data.globalVariableLists, expected)
  if (context?.unsupported) return unsupported(context.unsupported)
  if (context?.graphExternals.size) {
    const { serializePouSignatureToST } = upstream('./src/frontend/utils/PLC/pou-signature-serializer')
    for (const [path, extra] of context.graphExternals) {
      const model = graphContext.models.get(path)
      if (!model) return unsupported('Missing graph signature for native generated external')
      const p = model.pou
      graphContext.stubs.set(path, serializePouSignatureToST({
        ...p, variablesText: p.variablesText + '\n' + extra.trimEnd(),
      }))
    }
  }
  // A concrete library block in a graph needs the same native bundled
  // archive context as the Editor build. Keep the existing ST-only path.
  const graphNeedsLibraries = [...graphContext.models.values()].some(model =>
    model.rungs.some(rung => rung.nodes.some(node => node.type === 'block')))
  const libraries = prepareLibraries(upstream, refs, libraryArchives, graphNeedsLibraries)
  if (libraries?.unsupported) return unsupported(libraries.unsupported)
  const { compiler, result, locate } = analyzeSources(
    upstream, raw, context, libraries?.archives || [], graphContext.stubs)
  libraries?.verify()
  if (result.errors.length || !result.ast || !result.symbolTables) {
    return { status: 'analysis_errors', reason: 'STruC++ did not return an error-free analyzed source set', bindings: [] }
  }
  const globals = validateContext(context, result)
  if (globals?.unsupported) return unsupported(globals.unsupported)
  const { ast, symbolTables, stdFunctionRegistry } = result
  const librarySymbols = qualifyLibrarySymbols(libraries, ast, symbolTables)
  const libraryLineage = qualifiedLibraryLineage(upstream, librarySymbols, ast, symbolTables)
  const libraryMethods = qualifyLibraryMethods(librarySymbols, libraryLineage)
  if (librarySymbols.size + libraryMethods.methods.size > 10000) {
    return unsupported('Native library callable projection exceeds its result limit')
  }
  const { bindCallArguments, declaredCallParams, functionParamRequired, instanceCallParams } =
    upstream('strucpp/dist/semantic/call-binding.js')
  const { stripEnEno, bareVariableNames, lineageMembers } = upstream('strucpp/dist/ast-utils.js')
  const byPath = new Map(expected.map(p => [p.path, p]))
  const declarations = [...ast.programs, ...ast.functions, ...ast.functionBlocks]
  // The compiler's symbol table can replace an existing declaration. Check
  // one-to-one physical/AST identities independently before trusting a lookup.
  const owners = new Map()
  const seen = new Set()
  for (const declaration of declarations) {
    const location = locate(declaration.sourceSpan)
    const persisted = location && byPath.get(location.path)
    const kind = { ProgramDeclaration: 'program', FunctionDeclaration: 'function',
      FunctionBlockDeclaration: 'function-block' }[declaration.kind]
    if (!persisted || persisted.name.toUpperCase() !== declaration.name.toUpperCase() ||
        persisted.kind !== kind || seen.has(declaration.name.toUpperCase()) ||
        owners.has(location.path)) {
      return unsupported('Native AST identities differ from the persisted POU inventory')
    }
    owners.set(location.path, declaration)
    seen.add(declaration.name.toUpperCase())
  }
  if (owners.size !== expected.length) return unsupported('Native AST omitted persisted POUs')
  // Establish project datatype identity from the native AST, not the
  // spelling of a type in an interface or a compiler type annotation.
  // Synthetic GVL/inline types and library types are not physical .dt files.
  const typeNames = new Map()
  for (const file of raw.dataTypeFiles) {
    const name = file.relativePath.split('/').pop().replace(/\.dt$/i, '')
    const matches = ast.types.filter(t => locate(t.sourceSpan)?.path === file.relativePath)
    if (matches.length !== 1 || matches[0].inline || matches[0].library ||
        matches[0].name.toUpperCase() !== name.toUpperCase() ||
        ast.types.filter(t => t.name.toUpperCase() === name.toUpperCase()).length !== 1 ||
        symbolTables.lookupType(name)?.declaration !== matches[0] ||
        seen.has(name.toUpperCase()) || typeNames.has(name.toUpperCase())) {
      return unsupported('Native datatype identity differs from persisted inventory')
    }
    typeNames.set(name.toUpperCase(), { name, path: file.relativePath, declaration: matches[0] })
  }
  const bindings = []
  const typeBindings = []
  const memberBindings = []
  const graphBindings = []
  const graphBlocks = []
  const graphInterfaces = mixed ? graphProjectInterfaces(upstream, expected) : []
  const builtinBlocks = graphNeedsLibraries && libraries
    ? qualifyLibrarySymbols({ unique: libraries.builtinBlocks }, ast, symbolTables) : new Map()
  const limit = 10000
  // Return a physical owner and actual native declaration identity. These
  // relationships navigate to an interface/structure member; none grants
  // permission to replace a declaration, label or expression in source.
  const memberTarget = (owner, declaration, member) => {
    const location = locate(owner.sourceSpan)
    if (!location || locate(declaration.sourceSpan)?.path !== location.path) return null
    if (owner.kind === 'TypeDeclaration') {
      const type = typeNames.get(owner.name.toUpperCase())
      if (!type || type.declaration !== owner || type.path !== location.path ||
          libraries?.reserved.has(owner.name.toUpperCase()) ||
          owner.definition.kind !== 'StructDefinition' ||
          !owner.definition.fields.includes(declaration)) return null
      return { owner: type.name, member, path: type.path }
    }
    const persisted = byPath.get(location.path)
    if (!persisted || owners.get(location.path) !== owner ||
        !['function', 'function-block'].includes(persisted.kind) ||
        libraries?.reserved.has(owner.name.toUpperCase()) ||
        !owner.varBlocks.some(b => ['VAR_INPUT', 'VAR_OUTPUT', 'VAR_IN_OUT'].includes(b.blockType) &&
          b.declarations.includes(declaration))) return null
    const scope = persisted.kind === 'function'
      ? symbolTables.getFunctionScope(owner.name) : symbolTables.getFBScope(owner.name)
    if (scope?.lookupLocal(member)?.declaration !== declaration) return null
    return { owner: persisted.name, member, path: location.path }
  }
  const persistedLines = new Map(raw.pouFiles.map(p => [p.relativePath, p.content.split('\n')]))
  // Use native lexical scopes and declaration identity, not type-name text
  // alone. Do not infer the binding of inherited members or methods.
  for (const [path, owner] of owners) {
    if (owner.kind === 'FunctionBlockDeclaration' &&
        (owner.extends || owner.methods.length || owner.properties.length)) continue
    const scope = owner.kind === 'ProgramDeclaration'
      ? symbolTables.getProgramScope(owner.name)
      : owner.kind === 'FunctionDeclaration'
        ? symbolTables.getFunctionScope(owner.name)
        : symbolTables.getFBScope(owner.name)
    if (!scope) return unsupported('Native lexical scope is unavailable')
    // References in declared variables, inline array element types and the
    // Function return signature. These are declaration-level navigation:
    // no invented body coordinates or editable token spans.
    const referenced = new Map()
    const recordType = (type, declaration, name) => {
      if (!type || type.inlineDefinition || type.isReference ||
          type.referenceKind !== 'none' || type.elementReferenceChain?.length) return
      const typeName = type.elementTypeName || type.name
      const target = typeNames.get(typeName.toUpperCase())
      const location = locate(type.sourceSpan)
      if (!target || !location || location.path !== path ||
          libraries?.reserved.has(typeName.toUpperCase()) ||
          symbolTables.lookupType(typeName)?.declaration !== target.declaration) return
      if (declaration && scope.lookupLocal(name)?.declaration !== declaration) return
      referenced.set(target.path, { path, target: { name: target.name, path: target.path } })
    }
    for (const block of owner.varBlocks) {
      for (const declaration of block.declarations) {
        for (const name of declaration.names) recordType(declaration.type, declaration, name)
      }
    }
    if (owner.kind === 'FunctionDeclaration') recordType(owner.returnType, null, null)
    typeBindings.push(...referenced.values())
    if (typeBindings.length > limit) return unsupported('Native datatype projection exceeds its result limit')
    if (graphContext.models.has(path)) {
      const model = graphContext.models.get(path)
      const globalResolver = createGraphGlobalResolver(upstream, globals, model, owner, scope)
      graphBindings.push(...directVariableBindings(upstream, model, path, owner, scope))
      graphBindings.push(...directGlobalBindings(model, path, globalResolver))
      graphBlocks.push(...blockBindings(upstream, model, path, owner, scope, {
        symbolTables, ast, owners, byPath, locate, memberTarget, graphInterfaces,
        librarySymbols, builtinBlocks, libraries, stdFunctionRegistry, globalResolver,
      }))
      if (graphBindings.length + graphBlocks.reduce((n, block) => n + 1 + block.pins.length, 0) > limit) {
        return unsupported('Native graph reference projection exceeds its result limit')
      }
      // Synthetic bodies are never persisted body sites.
      continue
    }
    const ownDeclarations = new Set(owner.varBlocks
      .filter(block => !['VAR_GLOBAL', 'VAR_EXTERNAL'].includes(block.blockType))
      .flatMap(block => block.declarations))
    const local = name => {
      const symbol = scope.lookupLocal(name)
      return symbol && ['variable', 'constant'].includes(symbol.kind) &&
        ownDeclarations.has(symbol.declaration) &&
        !symbol.isExternal && !symbol.isGlobal ? symbol : undefined
    }
    const bare = node => node && node.kind === 'VariableExpression' &&
      !node.instancePath && !node.typedLiteral && !node.isDereference &&
      !node.subscripts.length && !node.fieldAccess.length && !node.accessChain?.length
    const projectBlock = name => {
      const fb = symbolTables.lookupFunctionBlock(name)
      const block = fb?.declaration
      if (!block || fb.libraryName || libraries?.reserved.has(name.toUpperCase()) ||
          !ast.functionBlocks.includes(block) || block.extends || block.implements?.length ||
          block.methods.length || block.properties.length) return undefined
      const location = locate(block.sourceSpan)
      return location && owners.get(location.path) === block ? block : undefined
    }
    const access = createAccessResolver(upstream, ast, typeNames, projectBlock, local,
      libraries?.reserved || new Set())
    const aggregateAccess = node => node?.kind === 'VariableExpression' && node.resolvedType &&
      access.resolve(node, local(node.name))
    const simpleAccess = node => bare(node) || (node && node.kind === 'VariableExpression' &&
      !node.instancePath && !node.typedLiteral && !node.isDereference && !node.subscripts.length &&
      node.accessChain?.length === 1 && node.accessChain[0].kind === 'field') || Boolean(aggregateAccess(node))
    const add = (kind, name, node, target) => {
      const location = locate(node.sourceSpan)
      if (!location || location.path !== path) return
      // Only contiguous GVL names are projected in this increment. A valid
      // but differently spaced access must not invalidate unrelated evidence.
      if (kind.startsWith('global_') && name.includes('.')) {
        const line = persistedLines.get(path)?.[location.line - 1]
        if (line?.slice(location.column - 1, location.column - 1 + name.length).toUpperCase() !==
            name.toUpperCase()) return
      }
      bindings.push({ kind, name, location, ...(target ? { target } : {}) })
    }
    const addMember = (role, anchor, name, node, target) => {
      const location = locate(node.sourceSpan)
      if (!location || location.path !== path || !target) return
      // Native access steps have no individual field span. Use the root
      // token; named argument spans start at the actual formal label.
      const line = persistedLines.get(path)?.[location.line - 1]
      if (line?.slice(location.column - 1, location.column - 1 + name.length).toUpperCase() !==
          name.toUpperCase()) return
      memberBindings.push({ role, anchor, name, location, target })
    }
    // Access roles require AST context or the native formal argument binder.
    // Unqualified calls and reference/pointer formals stay role-incomplete.
    const roles = new Map()
    const statementCalls = new Set()
    const resolvedCalls = new Map()
    const callReceivers = new Set()
    const indexReads = new Set()
    const markIndices = expression => {
      if (expression?.kind !== 'VariableExpression') return
      const path = access.resolve(expression, local(expression.name))
      for (const index of path?.indices || []) {
        // For FB-array receivers only, the native checker may not annotate
        // a simple integer index. Its native scoped symbol is checked above.
        if (bare(index) && access.indexType(index)) indexReads.add(index)
        markRead(index)
      }
    }
    const markRead = expression => {
      if (!expression) return
      compiler.walkAST(expression, node => {
        if (['FunctionCallExpression', 'MethodCallExpression', 'RefExpression',
          'DrefExpression', 'NewExpression'].includes(node.kind)) return false
        if (node.kind === 'VariableExpression') {
          if (simpleAccess(node)) roles.set(node, 'local_read')
          markIndices(node)
          return false
        }
      })
    }
    // Qualify a callee once before binding its actual arguments. Reuse the
    // pinned compiler's argument binder and declaration/instance signature
    // helpers rather than recreating IEC parameter ordering or EN/ENO rules.
    const resolveMethod = node => {
      let instance, typeName, methodName, receiver
      if (node.kind === 'FunctionCallExpression' && !node.instance) {
        const parts = node.functionName.split('.')
        if (parts.length !== 2) return null
        instance = local(parts[0])
        methodName = parts[1]
        typeName = instance?.declaration.type.name
      } else if (node.kind === 'MethodCallExpression' && node.object.kind === 'VariableExpression') {
        receiver = node.object
        instance = local(receiver.name)
        const accessPath = access.resolve(receiver, instance)
        // The native checker uses the annotated elementary type name for
        // access-path receivers. Do not infer a different callee from the
        // path if the compiler did not qualify that exact leaf.
        if (!accessPath || accessPath.type.arrayDimensions || accessPath.type.elementTypeName ||
            receiver.resolvedType?.typeKind !== 'elementary' ||
            receiver.resolvedType.name.toUpperCase() !== accessPath.type.name.toUpperCase()) return null
        typeName = accessPath.type.name
        methodName = node.methodName
      } else return null
      const type = instance?.declaration.type
      if (!instance || instance.kind !== 'variable' || !typeName || type.isReference ||
          type.referenceKind !== 'none' || type.inlineDefinition ||
          (!receiver && (type.arrayDimensions || type.elementTypeName || instance.type?.typeKind === 'array'))) {
        return null
      }
      const qualified = libraryMethods.resolve(typeName, methodName)
      if (!qualified) return null
      const method = qualified.method
      if (method.returnType ? !node.resolvedType : !statementCalls.has(node)) return null
      // Match the native checker for linked-library methods.
      const members = lineageMembers(qualified.chain).variables
      const params = declaredCallParams(method.varBlocks, (decl, direction) =>
        direction === 'inout' || (direction === 'input' &&
          (decl.initialValue === undefined ||
            [...bareVariableNames(decl.initialValue)].some(name => members.has(name)))))
      return { kind: 'library_method', name: instance.name, target: qualified.identity,
        receiver, params, args: stripEnEno(node.arguments) }
    }
    const resolveCall = node => {
      if (node.kind === 'MethodCallExpression' ||
          (node.kind === 'FunctionCallExpression' && node.functionName.includes('.'))) {
        return resolveMethod(node)
      }
      if (node.kind !== 'FunctionCallExpression') return null
      const instance = local(node.functionName)
      if (instance) {
        const type = instance.declaration.type
        if (!statementCalls.has(node) || instance.kind !== 'variable' ||
            type.isReference || type.referenceKind !== 'none' || type.inlineDefinition ||
            symbolTables.lookupFunction(node.functionName)) return null
        let typeName = type.name
        if (node.instance) {
          if (node.instance.name !== node.functionName) return null
          const receiver = access.resolve(node.instance, instance)
          // The pinned compiler's instance signature handles a base array
          // element, not arbitrary nested call receivers.
          if (!receiver || receiver.steps.length !== 1 || receiver.steps[0].kind !== 'subscript' ||
              receiver.type.arrayDimensions || receiver.type.elementTypeName) return null
          typeName = receiver.type.name
        } else if (type.arrayDimensions || type.elementTypeName || instance.type?.typeKind === 'array') {
          return null
        }
        const fb = symbolTables.lookupFunctionBlock(typeName)
        if (!fb || fb.declaration.isAbstract) return null
        const archive = librarySymbols.get(typeName.toUpperCase())
        let kind, target
        let lineage = [fb.declaration]
        if (archive && archive.symbol === fb && archive.identity.kind === 'library_fb_instance') {
          lineage = libraryLineage(typeName)
          if (!lineage) return null
          kind = 'library_fb_instance'
          target = archive.identity
        } else {
          if (!ast.functionBlocks.includes(fb.declaration) || fb.libraryName ||
              fb.declaration.extends || fb.declaration.implements?.length ||
              libraries?.reserved.has(typeName.toUpperCase())) return null
          const location = locate(fb.declaration.sourceSpan)
          if (!location || owners.get(location.path) !== fb.declaration) return null
          kind = 'fb_instance'
          target = { name: byPath.get(location.path).name, path: location.path }
        }
        const signature = instanceCallParams(lineage.map(block => declaredCallParams(block.varBlocks)))
        const ownsEnEno = signature.params.some(p => p.name === 'EN' || p.name === 'ENO')
        return { kind, name: instance.name, target, receiver: node.instance,
          params: signature.params, positionalParams: signature.positionalParams,
          args: ownsEnEno ? node.arguments : stripEnEno(node.arguments) }
      }
      if (node.instance || !node.resolvedType || scope.lookupLocal(node.functionName)) return null
      // The native type checker binds standard functions/conversions before
      // user-function signatures. A name collision is not proof of the latter.
      const upper = node.functionName.toUpperCase()
      if (stdFunctionRegistry.lookup(upper) || stdFunctionRegistry.resolveConversion(upper)) return null
      const symbol = symbolTables.lookupFunction(node.functionName)
      if (!symbol) return null
      const archive = librarySymbols.get(upper)
      if (archive && archive.symbol === symbol && archive.identity.kind === 'library_function') {
        // The native library function symbol has the reconstructed formal
        // declarations and default-value metadata. Variadic calls remain
        // unsupported in this initial archive-qualified projection.
        if (symbol.variadic || ast.functions.includes(symbol.declaration)) return null
        const params = symbol.parameters.map(param => {
          const direction = param.isInOut ? 'inout' : param.isOutput ? 'output' : param.isInput ? 'input' : null
          return { name: param.name.toUpperCase(), direction, declaration: param.declaration,
            required: functionParamRequired(direction,
              param.initialValue !== undefined || param.declaration.initialValue !== undefined) }
        })
        if (params.some(param => !param.direction)) return null
        return { kind: 'library_function', name: archive.identity.name, target: archive.identity,
          params, args: stripEnEno(node.arguments) }
      }
      if (!ast.functions.includes(symbol.declaration) || libraries?.reserved.has(upper)) return null
      const target = locate(symbol.declaration.sourceSpan)
      if (!target || owners.get(target.path) !== symbol.declaration) return null
      const params = declaredCallParams(symbol.declaration.varBlocks,
        (decl, direction) => functionParamRequired(direction, decl.initialValue !== undefined))
      return { kind: 'function', name: byPath.get(target.path).name,
        target: { name: byPath.get(target.path).name, path: target.path },
        params, args: stripEnEno(node.arguments) }
    }
    const qualifyArguments = (call, node) => {
      const bound = bindCallArguments(call.params, call.args, node.sourceSpan, {
        calleeLabel: call.name,
        ...(call.positionalParams === undefined ? {} : { positionalParams: call.positionalParams }),
      })
      if (bound.diagnostics.length) return false
      bound.slots.forEach((arg, index) => {
        if (!arg) return
        const param = call.params[index]
        if (!param || param.declaration.type.isReference ||
            param.declaration.type.referenceKind !== 'none') return
        // The compiler's bound slot identifies the formal declaration,
        // not an unrelated same-spelled local or named association.
        if (['function', 'fb_instance'].includes(call.kind) && call.target?.path) {
          const formalOwner = owners.get(call.target.path)
          const member = param.declaration.names.find(n => n.toUpperCase() === param.name)
          if (formalOwner && member &&
              (param.direction === 'output' ? arg.isOutput : !arg.isOutput)) {
            const target = memberTarget(formalOwner, param.declaration, member)
            const role = { input: 'write', output: 'read', inout: 'inout' }[param.direction]
            if (role && (arg.name === undefined || arg.name.toUpperCase() === param.name)) {
              addMember(role, arg.name === undefined ? 'positional_call' : 'named_argument',
                arg.name ?? call.name, arg.name === undefined ? node : arg, target)
            }
          }
        }
        if (param.direction === 'input') {
          if (!arg.isOutput) markRead(arg.value)
        } else if (simpleAccess(arg.value)) {
          markIndices(arg.value)
          if (param.direction === 'output' && arg.isOutput) roles.set(arg.value, 'local_write')
          if (param.direction === 'inout' && !arg.isOutput) roles.set(arg.value, 'local_inout')
        }
      })
      return true
    }
    // First qualify statement contexts and gather the owning call statements.
    for (const statement of owner.body) {
      compiler.walkAST(statement, node => {
        switch (node.kind) {
          case 'FunctionCallStatement':
            statementCalls.add(node.call)
            break
          case 'AssignmentStatement':
            if (simpleAccess(node.target)) roles.set(node.target, 'local_write')
            markIndices(node.target)
            markRead(node.value)
            break
          case 'IfStatement': case 'ElsifClause': case 'WhileStatement': case 'RepeatStatement':
            markRead(node.condition)
            break
          case 'CaseStatement':
            markRead(node.selector)
            break
          case 'ForStatement':
            markRead(node.start)
            markRead(node.end)
            markRead(node.step)
            break
        }
      })
      compiler.walkAST(statement, node => {
        const call = resolveCall(node)
        if (!call || !qualifyArguments(call, node)) return
        resolvedCalls.set(node, call)
        if (call.receiver) {
          callReceivers.add(call.receiver)
          markIndices(call.receiver)
        }
      })
      compiler.walkAST(statement, node => {
        if (callReceivers.has(node)) return
        if (simpleAccess(node) && node.resolvedType) {
          const global = bindGlobal(globals, owner, scope, node)
          const role = roles.get(node)
          if (global && role) {
            add(role.replace('local_', 'global_'), global, node)
            return
          }
        }
        if (node.kind === 'VariableExpression' && !bare(node) && roles.has(node)) {
          const aggregate = aggregateAccess(node)
          const symbol = local(node.name)
          const role = roles.get(node)
          if (aggregate && symbol && ['local_read', 'local_write', 'local_inout'].includes(role)) {
            add(role.replace('local_', 'local_part_'), symbol.name, node)
            const member = aggregate.member
            if (member) {
              addMember(role.replace('local_', ''), 'member_root', symbol.name, node,
                memberTarget(member.owner, member.declaration, member.member))
            }
            return
          }
        }
        if (bare(node) && (node.resolvedType || indexReads.has(node))) {
          const symbol = local(node.name)
          if (symbol && !symbol.declaration.type.isReference &&
              symbol.declaration.type.referenceKind === 'none' &&
              !symbol.declaration.type.arrayDimensions && !symbol.declaration.type.elementTypeName &&
              symbol.type?.typeKind !== 'array') {
            add(roles.get(node) || 'local_reference', symbol.name, node)
          }
          return
        }
        const call = resolvedCalls.get(node)
        if (call) add(call.kind, call.name, call.receiver || node, call.target)
      })
      if (bindings.length + memberBindings.length > limit) {
        return unsupported('Native reference projection exceeds its result limit')
      }
    }
  }
  return { status: 'analyzed', reason: mixed
    ? 'Scoped ST bodies and verified native LD/FBD signatures, variable nodes and concrete block bindings'
    : 'Scoped project calls, datatype and variable references in an error-free ST source set',
    bindings, typeBindings, memberBindings, graphBindings, graphBlocks, librarySymbols: [
      ...librarySymbols.values(), ...libraryMethods.methods.values(),
    ].map(item => item.identity) }
}

// The optional whole-project probe retains the existing native AST search
// output. Name collection/type annotations alone do not prove a binding.
function semanticEvidence(upstream, raw, data, query, limit) {
  const resource = data.configurations.resource
  if (data.pous.some(p => p.body.language !== 'st') ||
      resource.globalVariables.length || data.globalVariableLists.length || data.libraries.length) {
    return { status: 'unsupported', reason: 'Semantic probe requires ST-only POUs and no external globals, GVLs or optional libraries' }
  }
  if (!raw.pouFiles.length && !raw.dataTypeFiles.length) return { status: 'unsupported', reason: 'No ST sources' }
  const { compiler, result, locate } = analyzeSources(upstream, raw)
  const { collectReferences } = compiler
  const diagnostics = [...(result.errors || []), ...(result.warnings || [])]
  if (result.errors.length || !result.ast) {
    return {
      status: 'analysis_errors', error_count: result.errors.length,
      diagnostics: diagnostics.slice(0, limit), references: [],
    }
  }
  const matches = collectReferences(result.ast, query.toUpperCase())
  const references = matches.slice(0, limit).map(node => ({
    kind: node.kind, location: locate(node.sourceSpan),
    // A native type is evidence of analysis, not a unique binding of a same-named variable.
    resolved_type: node.resolvedType?.name || null,
    name: node.functionName || node.name || null,
  }))
  return {
    status: 'analyzed', error_count: 0, diagnostics: diagnostics.slice(0, limit),
    total_references: matches.length, references, truncated: matches.length > limit || diagnostics.length > limit,
  }
}

// Editor impact is candidate discovery. In particular its textual scan also
// finds comments and strings and its global scan only visits VAR_EXTERNALs.
// Never use this output as binding, absence, or mutation authorization.
function variableImpact(upstream, data, query, kind, limit) {
  if (!['local_variable', 'global_variable'].includes(kind)) return null
  const identifier = /^[A-Za-z_][A-Za-z0-9_]*$/
  const equal = (a, b) => a.toLowerCase() === b.toLowerCase()
  let variable, owner = '', scope
  if (kind === 'local_variable') {
    const parts = query.split('.')
    if (parts.length !== 2 || !parts.every(part => identifier.test(part))) {
      return { status: 'unsupported', reason: 'Expected POU.Variable identity' }
    }
    const owners = data.pous.filter(p => equal(p.name, parts[0]))
    const vars = owners.length === 1
      ? owners[0].interface.variables.filter(v => equal(v.name, parts[1])) : []
    if (vars.length !== 1 || ['external', 'global'].includes(vars[0].class)) {
      return { status: 'unsupported', reason: 'Local declaration is absent or ambiguous' }
    }
    owner = owners[0].name
    variable = vars[0]
    scope = 'local'
  } else {
    if (!identifier.test(query)) return { status: 'unsupported', reason: 'GVL members require separate impact analysis' }
    const vars = data.configurations.resource.globalVariables.filter(v => equal(v.name, query))
    if (vars.length !== 1) return { status: 'unsupported', reason: 'Resource global is absent or ambiguous' }
    variable = vars[0]
    scope = 'global'
  }
  const ladders = data.pous.filter(p => p.body.language === 'ld').map(p => p.body.value)
  const fbds = data.pous.filter(p => p.body.language === 'fbd').map(p => p.body.value)
  const find = upstream('./src/frontend/utils/variable-references').findAllReferencesToVariable
  const impact = find(variable.name, variable.type, owner, data.pous, ladders, fbds, scope)
  return {
    status: 'analyzed', scope, name: variable.name, owner: owner || null,
    total_references: impact.totalReferences, references: impact.references.slice(0, limit),
    truncated: impact.totalReferences > limit,
  }
}

function inspectProject(upstream, request) {
  const { raw, expected, name, type, includeModel = false } = JSON.parse(request.source)
  const parsed = upstream('./src/backend/shared/utils/parse-project-files')
    .parseRawProjectFiles({ ...raw, projectPath: '/native-model' })
  const warnings = [...(parsed.fatalErrors || []), ...(parsed.warnings || [])]
  if (parsed.dataTypesNeedMigration || parsed.unparsedDataTypeFiles?.length) {
    warnings.push('Native data type migration or recovery is required')
  }
  if ((parsed.projectData.servers || []).length !== raw.serverFiles.length ||
      (parsed.projectData.remoteDevices || []).length !== raw.remoteDeviceFiles.length) {
    warnings.push('Native parser omitted device or server files')
  }
  if (parsed.meta.name !== name || parsed.meta.type !== type) warnings.push('Native metadata mismatch')
  if (parsed.projectData.dataTypes.length !== raw.dataTypeFiles.length) {
    warnings.push('Native parser omitted or deduplicated data type files')
  }
  const pous = parsed.projectData.pous
  if (pous.length !== expected.length) warnings.push('Native parser omitted or deduplicated POU files')
  for (const e of expected) {
    const p = pous.find(item => item.name === e.name && item.pouType === e.kind)
    if (!p || p.body.language !== e.language) {
      warnings.push('Native POU identity mismatch: ' + e.name)
      continue
    }
    const body = typeof p.body.value === 'string' ? p.body.value.trim() : p.body.value
    if (!isDeepStrictEqual(body, e.body)) warnings.push('Native POU body differs from persisted source: ' + e.name)
    if (e.returnType !== (p.interface?.returnType || null)) {
      warnings.push('Native return type mismatch: ' + e.name)
    }
    const header = inspectPouHeader(upstream, e.header, e.documentation, e.kind)
    if (header.name !== p.name || header.documentation !== (p.documentation || null)) {
      warnings.push('Native POU header/documentation differs from persisted source: ' + e.name)
    }
    // Parse the independently isolated interface with the same upstream
    // declaration parser/context used by the Editor's whole-POU parser.
    const parseVariables = upstream('./src/frontend/utils/generate-iec-string-to-variables')
      .parseIecStringToVariables
    try {
      const expectedVariables = e.declarations.trim() ? parseVariables(e.declarations) : []
      if (!isDeepStrictEqual(expectedVariables.map(projectVariable), p.interface.variables.map(projectVariable))) {
        warnings.push('Native POU interface differs from persisted declarations: ' + e.name)
      }
    } catch (error) {
      warnings.push('Native POU declarations could not be independently verified: ' + e.name)
    }
  }
  if (warnings.length) return { warnings }
  const store = upstream('./src/frontend/store').createOpenPLCStore()
  store.getState().projectActions.setProject({ meta: parsed.meta, data: parsed.projectData })
  const { data } = store.getState().project
  const resource = data.configurations.resource
  const schemas = upstream('./src/backend/shared/types/PLC/open-plc')
  let configuration
  try {
    const stored = JSON.parse(raw.projectJson).data
    configuration = {
      execution: inspectExecution(schemas, resource),
      globals: inspectGlobals(schemas, stored.configuration.resource),
      gvls: inspectGvls(schemas, stored.globalVariableLists ?? []),
      io: type === 'plc-library' ? null : inspectIO(upstream,
        raw.deviceConfig ? JSON.parse(raw.deviceConfig) : {}, raw.pinMapping ? JSON.parse(raw.pinMapping) : {}),
      communication: projectCommunication(data.servers || [], data.remoteDevices || []),
    }
  } catch (error) {
    return { warnings: ['Native configuration projection failed: ' + error.message] }
  }
  const summary = {
    name, type,
    pous: {
      programs: data.pous.filter(p => p.pouType === 'program').map(p => p.name),
      function_blocks: data.pous.filter(p => p.pouType === 'function-block').map(p => p.name),
      functions: data.pous.filter(p => p.pouType === 'function').map(p => p.name),
    },
    datatypes: data.dataTypes.map(d => d.name),
    global_variables: configuration.globals.map(v => v.name),
    execution: {
      tasks: configuration.execution.tasks.map(t => t.name),
      program_instances: configuration.execution.program_instances.map(i => i.name),
    },
    io: configuration.io === null ? null : {
      device_board: configuration.io.device_board,
      mapping_count: configuration.io.io_points.length,
    },
  }
  const projection = { warnings, summary }
  if (includeModel) {
    // Preserve native field names and values. Public MCP domain mapping belongs in Python.
    projection.model = {
      pous: data.pous,
      dataTypes: data.dataTypes,
      resource,
      globalVariableLists: data.globalVariableLists || [],
      libraries: data.libraries || [],
      servers: data.servers || [],
      remoteDevices: data.remoteDevices || [],
      deviceConfiguration: parsed.deviceConfiguration,
      devicePinMapping: parsed.devicePinMapping,
      // Reuse the same projection functions as the scoped declaration/type readers.
      inspection: {
        pouInterfaces: data.pous.map(p => ({
          name: p.name, kind: p.pouType, language: p.body.language,
          variables: p.interface.variables.map(projectVariable),
        })),
        datatypes: data.dataTypes.map(projectDatatype),
        libraries: libraryReferences(upstream, data.libraries || []),
        pouSignatures: projectCallableSignatures(upstream, data.pous),
        configuration,
      },
    }
  }
  if (!request.query) return projection
  const search = upstream('./src/frontend/utils/PLC/project-search').searchProject
  const localParts = request.kind === 'local_variable' ? request.query.split('.') : []
  const searchQuery = localParts.length === 2 ? localParts[1] : request.query
  const result = search(data, searchQuery, {
    caseSensitive: false, regularExpression: false, elementFilters: [],
  })
  if (!result.ok) throw new Error('Native project search failed')
  const limit = 250
  const evidence = {
    scope: 'whole_project', search_query: searchQuery, total_matches: result.matches.length,
    matches: result.matches.slice(0, limit), truncated: result.matches.length > limit,
    type_references: [], global_variable_list_references: null,
    variable_impact: variableImpact(upstream, data, request.query, request.kind, limit),
  }
  if (request.kind === 'data_type' && data.dataTypes.some(d => d.name.toLowerCase() === request.query.toLowerCase())) {
    const find = upstream('./src/frontend/utils/data-type-references').findAllReferencesToDataType
    const impact = find(request.query, data.pous, resource.globalVariables, data.dataTypes, data.globalVariableLists)
    evidence.type_references = impact.references.slice(0, limit)
    evidence.type_reference_count = impact.totalReferences
    evidence.truncated ||= impact.totalReferences > limit
  }
  if (request.kind === 'global_variable_list' &&
      data.globalVariableLists.some(g => g.name.toLowerCase() === request.query.toLowerCase())) {
    const find = upstream('./src/frontend/utils/PLC/global-variable-list-references').findGlobalVariableListReferences
    const impact = find(request.query, data.pous)
    evidence.global_variable_list_references = {
      total: impact.totalReferences, by_pou: Object.fromEntries([...impact.byPou].slice(0, limit)),
    }
    evidence.truncated ||= impact.byPou.size > limit
  }
  evidence.semantic = semanticEvidence(upstream, raw, data, searchQuery, limit)
  return { ...projection, evidence }
}

module.exports = { inspectProject, inspectCallBindings }
