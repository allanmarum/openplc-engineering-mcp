/* Read-only LD/FBD binding of concrete blocks to native declarations. */
'use strict'

const upper = name => name.toUpperCase()
const identifier = value => typeof value === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(value)
const unique = names => new Set(names).size === names.length
const sameType = (a, b) => typeof a === 'string' && typeof b === 'string' && upper(a) === upper(b)
const direction = cls => ({ input: 'input', output: 'output', inOut: 'inout' })[cls]
const plain = type => type && !type.isReference && type.referenceKind === 'none' &&
  !type.arrayDimensions && !type.elementTypeName && !type.inlineDefinition &&
  !type.referenceChain?.length && !type.elementReferenceChain?.length

function graphProjectInterfaces(upstream, expected) {
  const { parseIecStringToVariables } = upstream('./src/frontend/utils/generate-iec-string-to-variables')
  return expected.map(p => ({
    name: p.name, pouType: p.kind,
    interface: {
      variables: p.declarations.trim() ? parseIecStringToVariables(p.declarations) : [],
      ...(p.returnType ? { returnType: p.returnType } : {}),
    },
  }))
}

function blockBindings(upstream, model, path, owner, scope, ctx) {
  const { findAllReferencesToVariable, validateVariableReference } =
    upstream('./src/frontend/utils/variable-references')
  const { isBaseTypeName } = upstream('./src/frontend/utils/iec-types-registry')
  const { resolveFunctionBlockPins } = upstream('./src/frontend/utils/PLC/function-block-pins')
  const { declaredCallParams } = upstream('strucpp/dist/semantic/call-binding.js')
  const { validateVariableType } = upstream('./src/frontend/utils/PLC/validate-variable-type')
  const { pou, rungs } = model
  const ld = pou.body.language === 'ld'
  const variables = pou.interface.variables
  const { symbolTables, ast, owners, byPath, locate, memberTarget, graphInterfaces,
    librarySymbols, builtinBlocks, libraries, stdFunctionRegistry, globalResolver } = ctx
  const own = new Set(owner.varBlocks
    .filter(b => !['VAR_EXTERNAL', 'VAR_GLOBAL'].includes(b.blockType))
    .flatMap(b => b.declarations))
  const variable = (cached, write = false, elementary = false) => {
    if (elementary) {
      const global = globalResolver.resolve(cached, write)
      if (global) return global
    }
    if (!cached || !identifier(cached.name) || !cached.type ||
        typeof cached.type.value !== 'string') return null
    const v = variables.find(item => sameType(item.name, cached.name))
    const symbol = scope.lookupLocal(cached.name)
    if (!v || !symbol || !['variable', 'constant'].includes(symbol.kind) ||
        !own.has(symbol.declaration) || symbol.isExternal || symbol.isGlobal ||
        !plain(symbol.declaration.type) || !sameType(symbol.declaration.type.name, v.type.value) ||
        !sameType(v.type.value, cached.type.value)) return null
    if (elementary && (v.type.definition !== 'base-type' || !isBaseTypeName(v.type.value) ||
        !validateVariableReference(v.name, cached.type, variables).isValid)) return null
    if (write && (!['local', 'output', 'inOut', 'temp'].includes(v.class) ||
        symbol.kind === 'constant' || v.flag === 'constant' || /^%I/i.test(v.location || ''))) return null
    return { v, symbol }
  }
  const impactCache = new Map()
  const impacted = (binding, rung, node, elementType, connectionIndex) => {
    if (binding.global) return globalResolver.impacted(binding, rung, node, elementType, connectionIndex)
    const v = binding.v
    if (!impactCache.has(v.name)) {
      impactCache.set(v.name, findAllReferencesToVariable(v.name, v.type, pou.name, [pou],
        ld ? [pou.body.value] : [], ld ? [] : [pou.body.value], 'local').references)
    }
    return impactCache.get(v.name).some(ref =>
      ref.pouName === pou.name && ref.editorType === (ld ? 'ladder' : 'fbd') &&
      ref.nodeId === node.id && (!ld || ref.rungId === rung.id) &&
      ref.elementType === elementType && ref.connectionIndex === connectionIndex)
  }
  const handle = (node, id, type) => {
    if (!node || !Array.isArray(node.data?.handles)) return false
    const found = node.data.handles.filter(h => h?.id === id && h.type === type)
    return found.length === 1
  }
  const bindings = []
  for (const rung of rungs) {
    if (!unique(rung.edges.map(edge => edge.id))) continue
    const nodes = new Map(rung.nodes.map(n => [n.id, n]))
    const validEdge = edge => handle(nodes.get(edge.source), edge.sourceHandle, 'source') &&
      handle(nodes.get(edge.target), edge.targetHandle, 'target')
    for (const node of rung.nodes) {
      const data = node.data, variant = data?.variant
      if (node.type !== 'block' || !identifier(variant?.name) ||
          !['function-block', 'function'].includes(variant.type) ||
          data.executionControl || variant.extensible || !Array.isArray(variant.variables) ||
          variant.variables.length > 128 ||
          !Array.isArray(data.handles) || !unique(data.handles.map(h => h?.id))) continue
      const fb = variant.type === 'function-block'
      const name = variant.name, key = upper(name)
      let instance = null
      if (fb) {
        const binding = variable(data.variable, true)
        if (!binding || binding.v.class !== 'local' || !sameType(binding.v.type.value, name) ||
            !impacted(binding, rung, node, 'block-instance')) continue
        instance = binding.v.name
      } else if (data.variable?.name || scope.lookupLocal(name) ||
          stdFunctionRegistry?.lookup(name) || stdFunctionRegistry?.resolveConversion(name)) continue

      const native = fb ? symbolTables.lookupFunctionBlock(name) : symbolTables.lookupFunction(name)
      if (!native) continue
      const declaration = native.declaration
      let target, targetKind, targetPath = null, nativePins
      const location = locate(declaration.sourceSpan)
      const persisted = location && byPath.get(location.path)
      if (persisted && owners.get(location.path) === declaration &&
          persisted.kind === variant.type && sameType(persisted.name, name) &&
          !libraries?.reserved.has(key) &&
          (fb ? ast.functionBlocks.includes(declaration) && !native.libraryName : ast.functions.includes(declaration))) {
        if (fb && (declaration.extends || declaration.implements?.length || declaration.isAbstract ||
            declaration.methods.length || declaration.properties.length)) continue
        target = persisted.name
        targetKind = 'pou'
        targetPath = persisted.path
        nativePins = fb ? resolveFunctionBlockPins(name, graphInterfaces, [])
          : graphInterfaces.find(p => sameType(p.name, name))?.interface.variables
      } else if (fb) {
        // Only uniquely selected concrete FBs or trusted builtin manifests.
        // Inherited/opaque/overloaded graph signatures stay incomplete.
        const entry = librarySymbols.get(key) || builtinBlocks.get(key)
        if (entry?.identity.kind !== 'library_fb_instance' || entry.symbol !== native ||
            declaration.extends || declaration.isAbstract || declaration.implements?.length) continue
        const archive = libraries?.archives.find(a =>
          a.manifest.name === entry.identity.library && a.manifest.version === entry.identity.version)
        const manifest = archive?.manifest.functionBlocks.find(f => sameType(f.name, name))
        if (!manifest || manifest.implementation) continue
        nativePins = resolveFunctionBlockPins(name, [], [archive.manifest])
        const builtin = builtinBlocks.get(key) === entry
        target = builtin ? entry.identity.name : entry.identity.library + '::' + entry.identity.name
        targetKind = builtin ? 'builtin_function_block' : 'library_function_block'
      } else continue
      if (!nativePins || nativePins.length > 128) continue
      const params = declaredCallParams(declaration.varBlocks)
      const pins = nativePins.filter(p => direction(p.class))
      if (!unique(params.map(p => p.name)) || params.length !== pins.length ||
          !pins.every(pin => {
            const param = params.find(p => sameType(p.name, pin.name))
            return param && direction(pin.class) === param.direction &&
              param.direction !== 'inout' && plain(param.declaration.type) &&
              pin.type.definition === 'base-type' && isBaseTypeName(pin.type.value) &&
              sameType(pin.type.value, param.declaration.type.name) &&
              (targetPath === null || memberTarget(declaration, param.declaration, pin.name))
          })) continue
      const expectedPins = pins.map(pin => ({
        name: pin.name, direction: direction(pin.class), type: pin.type.value,
      }))
      // A function result is a synthetic OUT pin, not a VAR_OUTPUT member.
      if (!fb) {
        if (!plain(declaration.returnType) || !isBaseTypeName(declaration.returnType.name) ||
            expectedPins.some(p => sameType(p.name, 'OUT'))) continue
        expectedPins.push({ name: 'OUT', direction: 'output', type: declaration.returnType.name, result: true })
      }
      const cachedPins = variant.variables.filter(v => direction(v?.class))
      if (ld && ['input', 'output'].some(dir => {
        const first = cachedPins.find(p => direction(p.class) === dir)?.name
        const handles = dir === 'input' ? data.inputHandles : data.outputHandles
        const connector = dir === 'input' ? data.inputConnector : data.outputConnector
        return first && (handles?.[0]?.id !== first || connector?.id !== first)
      })) continue
      if (!expectedPins.length || !unique(expectedPins.map(p => upper(p.name))) ||
          cachedPins.length !== expectedPins.length ||
          !unique(cachedPins.map(p => upper(p.name))) ||
          !expectedPins.every(pin => {
            const cached = cachedPins.find(p => sameType(p.name, pin.name))
            return cached && direction(cached.class) === pin.direction &&
              cached.type?.definition === 'base-type' && sameType(cached.type.value, pin.type) &&
              handle(node, cached.name, pin.direction === 'input' ? 'target' : 'source')
          })) continue
      const associations = []
      const add = (pin, anchor, actual, proof) => associations.push({
        name: pin.name, direction: pin.direction, result: !!pin.result, anchor,
        actual: actual?.v.name ?? null, global: !!actual?.global, ...proof,
      })
      const compatible = (v, pin) => validateVariableType(v.type.value, pin.type).isValid
      for (const pin of expectedPins) {
        const pinHandle = cachedPins.find(p => sameType(p.name, pin.name)).name
        if (ld) {
          const rail = pin.direction === 'input' ? data.inputHandles?.[0]?.id : data.outputHandles?.[0]?.id
          const connections = Array.isArray(data.connectedVariables) ? data.connectedVariables : []
          const matches = connections.flatMap((conn, index) =>
            conn?.handleId === pinHandle ? [{ conn, index }] : [])
          if (matches.length === 1 && rail !== pinHandle) {
            const { conn, index } = matches[0]
            const actual = variable(conn.variable, pin.direction === 'output', true)
            if (conn.type === pin.direction && actual && compatible(actual.v, pin) &&
                impacted(actual, rung, node, 'block-connection', index)) {
              add(pin, 'connected', actual, { connectionIndex: index })
            }
          } else if (!matches.length && rail === pinHandle && sameType(pin.type, 'BOOL')) {
            // LD's native first input/output are rail connections; the wire
            // identifies a formal association, not a scalar actual variable.
            const edges = rung.edges.filter(e => pin.direction === 'input'
              ? e.target === node.id && e.targetHandle === pinHandle
              : e.source === node.id && e.sourceHandle === pinHandle)
            if (edges.length === 1 && validEdge(edges[0])) {
              const peer = nodes.get(pin.direction === 'input' ? edges[0].source : edges[0].target)
              if (peer && ['powerRail', 'contact', 'coil'].includes(peer.type)) {
                add(pin, 'rail', null, { edgeId: edges[0].id })
              }
            }
          }
        } else {
          const edges = rung.edges.filter(e => pin.direction === 'input'
            ? e.target === node.id && e.targetHandle === pinHandle
            : e.source === node.id && e.sourceHandle === pinHandle)
          if (pin.direction === 'input' && edges.length !== 1) continue
          // Only direct, concrete variable endpoints in this increment.
          // An output may have several sinks; one site per valid edge.
          for (const edge of edges) {
            if (!validEdge(edge)) continue
            const peer = nodes.get(pin.direction === 'input' ? edge.source : edge.target)
            const role = pin.direction === 'input' ? 'input-variable' : 'output-variable'
            if (peer?.type !== role || peer.data?.variant !== role ||
                (pin.direction === 'input' ? edge.sourceHandle !== 'output-variable'
                  : edge.targetHandle !== 'input-variable')) continue
            if (pin.direction === 'output' &&
                rung.edges.filter(e => e.target === peer.id && e.targetHandle === edge.targetHandle).length !== 1) continue
            const actual = variable(peer.data.variable, pin.direction === 'output', true)
            if (!actual || !compatible(actual.v, pin) || !impacted(actual, rung, peer, 'variable')) continue
            add(pin, 'wired', actual, { edgeId: edge.id })
          }
        }
      }
      bindings.push({ path, nodeId: node.id, rungId: rung.id, typeName: name,
        target, targetKind, targetPath, instance, pins: associations })
    }
  }
  return bindings
}

module.exports = { blockBindings, graphProjectInterfaces }
