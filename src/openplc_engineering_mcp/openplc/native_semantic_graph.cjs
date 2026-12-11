/* Native Editor signature and direct graphical variable reference adapter. */
'use strict'

const { isDeepStrictEqual } = require('node:util')
const { projectVariable } = require('./native_inspection.cjs')
const { resolveGlobalDeclaration } = require('./native_semantic_context.cjs')

const identifier = value => typeof value === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(value)
const upper = name => name.toUpperCase()
const unique = names => new Set(names).size === names.length

function prepareGraphs(upstream, raw, expected) {
  const { parseGraphicalPouFromString } = upstream('./src/frontend/utils/PLC/pou-text-parser')
  const { serializePouSignatureToST } = upstream('./src/frontend/utils/PLC/pou-signature-serializer')
  const { parseVariableDeclarations } = upstream('./src/frontend/utils/PLC/variable-declarations')
  const schemas = upstream('./src/middleware/shared/ports/flow-schemas')
  const stubs = new Map(), models = new Map()
  for (const e of expected) {
    if (e.language === 'st') continue
    const file = raw.pouFiles.find(p => p.relativePath === e.path)
    if (!file) throw new Error('Missing native graphical POU')
    const p = parseGraphicalPouFromString(file.content, e.language, e.kind)
    if (p.name !== e.name || p.pouType !== e.kind || p.body.language !== e.language ||
        (p.interface.returnType || null) !== e.returnType ||
        !isDeepStrictEqual(p.body.value, e.body) ||
        p.variablesText.trim() !== e.declarations.trim() ||
        p.body.value.name !== e.name) {
      throw new Error('Native graphical signature differs from persisted source')
    }
    const declared = parseVariableDeclarations(e.declarations, {})
    if (declared.errors.length ||
        !isDeepStrictEqual(declared.variables.map(projectVariable), p.interface.variables.map(projectVariable)) ||
        !unique(p.interface.variables.map(v => upper(v.name))) ||
        p.interface.variables.some(v => v.location && !/^%[A-Za-z0-9.]+$/.test(v.location))) {
      throw new Error('Unsupported or ambiguous graphical declarations')
    }
    const schema = e.language === 'ld' ? schemas.zodLadderFlowSchema : schemas.zodFBDFlowSchema
    const valid = schema.safeParse(p.body.value)
    if (!valid.success) throw new Error('Native graph schema rejected persisted body')
    const rungs = e.language === 'ld'
      ? p.body.value.rungs : [{ ...p.body.value.rung, id: p.body.value.rung.id ?? 'rung-0' }]
    if (!unique(rungs.map(rung => rung.id)) ||
        rungs.some(rung => !rung.id || !unique(rung.nodes.map(n => n.id)) ||
          rung.nodes.some(n => !n.id))) throw new Error('Ambiguous native graph identity')
    const nodeCount = rungs.reduce((total, rung) => total + rung.nodes.length, 0)
    const edgeCount = rungs.reduce((total, rung) => total + rung.edges.length, 0)
    if (nodeCount * p.interface.variables.length > 1000000 ||
        nodeCount * edgeCount > 1000000) {
      throw new Error('Native graph impact work exceeds its limit')
    }
    stubs.set(e.path, serializePouSignatureToST(p))
    models.set(e.path, { pou: p, rungs })
  }
  return { stubs, models }
}

// Native impact discovery plus exact scoped compiler declaration/type and
// the Editor's variable validator. A placed node denotes a potential access;
// it does not prove execution, wiring correctness or a runtime value.
function directVariableBindings(upstream, model, path, owner, scope) {
  const { findAllReferencesToVariable, validateVariableReference } =
    upstream('./src/frontend/utils/variable-references')
  const { isBaseTypeName } = upstream('./src/frontend/utils/iec-types-registry')
  const { pou, rungs } = model
  const ld = pou.body.language === 'ld'
  const ladder = ld ? [pou.body.value] : []
  const fbd = ld ? [] : [pou.body.value]
  const variables = pou.interface.variables
  const own = new Set(owner.varBlocks
    .filter(b => !['VAR_EXTERNAL', 'VAR_GLOBAL'].includes(b.blockType))
    .flatMap(b => b.declarations))
  const bindings = []
  for (const variable of variables) {
    if (!identifier(variable.name) || variable.type.definition !== 'base-type' ||
        !isBaseTypeName(variable.type.value) || ['external', 'global'].includes(variable.class)) continue
    const symbol = scope.lookupLocal(variable.name)
    if (!symbol || !['variable', 'constant'].includes(symbol.kind) || !own.has(symbol.declaration) ||
        symbol.isExternal || symbol.isGlobal || symbol.declaration.type.isReference ||
        symbol.declaration.type.referenceKind !== 'none' || symbol.declaration.type.arrayDimensions ||
        symbol.declaration.type.elementTypeName ||
        upper(symbol.declaration.type.name) !== upper(variable.type.value)) continue
    const impact = findAllReferencesToVariable(
      variable.name, variable.type, pou.name, [pou], ladder, fbd, 'local')
    for (const ref of impact.references) {
      if (ref.pouName !== pou.name || ref.editorType !== (ld ? 'ladder' : 'fbd')) continue
      const rung = ld ? rungs.find(r => r.id === ref.rungId) : rungs[0]
      const node = rung?.nodes.find(n => n.id === ref.nodeId)
      if (!node || !node.data || !node.data.variable ||
          typeof node.data.variable.name !== 'string' ||
          upper(node.data.variable.name) !== upper(variable.name) ||
          !node.data.variable.type ||
          !validateVariableReference(variable.name, node.data.variable.type, variables).isValid) continue
      let role
      if (ld && ref.elementType === node.type && ['contact', 'coil'].includes(node.type)) {
        if (upper(variable.type.value) !== 'BOOL') continue
        const allowed = ['default', 'negated', 'risingEdge', 'fallingEdge']
        if (node.type === 'coil') allowed.push('set', 'reset')
        if (!allowed.includes(node.data.variant)) continue
        role = node.type === 'contact' ? 'read' : 'write'
      } else if (!ld && ref.elementType === 'variable' &&
          ['input-variable', 'output-variable'].includes(node.type) &&
          node.data.variant === node.type) {
        role = node.type === 'input-variable' ? 'read' : 'write'
      } else continue
      if (role === 'write' && (!['local', 'output', 'inOut', 'temp'].includes(variable.class) ||
          symbol.kind === 'constant' || variable.flag === 'constant' ||
          /^%I/i.test(variable.location || ''))) continue
      bindings.push({ path, name: variable.name, role, nodeId: node.id, rungId: rung.id })
    }
  }
  return bindings
}

// Resource globals require an actual persisted external declaration. For
// qualified GVL members the Editor generates the external root from graph
// string values. That lowering is only candidate discovery: bind the actual
// scoped external against the verified native project model and backing type.
function createGraphGlobalResolver(upstream, context, model, owner, scope) {
  const { findAllReferencesToVariable, validateVariableReference } =
    upstream('./src/frontend/utils/variable-references')
  const { findGlobalVariableListReferences } =
    upstream('./src/frontend/utils/PLC/global-variable-list-references')
  const { isBaseTypeName } = upstream('./src/frontend/utils/iec-types-registry')
  const { pou, rungs } = model
  const ld = pou.body.language === 'ld'
  const variables = pou.interface.variables
  const impactCache = new Map()
  const listImpact = new Map()
  // Bound work for stale/crafted node labels as well as native impact scans.
  const count = rungs.reduce((n, r) => n + r.nodes.length +
    r.nodes.reduce((m, node) => m + (Array.isArray(node.data?.connectedVariables)
      ? node.data.connectedVariables.length : 0), 0), 0)
  const resolve = (cached, write = false) => {
    if (!context || typeof cached?.name !== 'string' || cached.type?.definition !== 'base-type' ||
        typeof cached.type.value !== 'string') return null
    const parts = cached.name.split('.')
    if (parts.length > 2 || !parts.every(identifier)) return null
    const [root, field] = parts
    const identity = resolveGlobalDeclaration(context, owner, scope, root, field ?? null)
    if (!identity || !isBaseTypeName(identity.variable.type.value)) return null
    let visible
    if (field === undefined) {
      const external = variables.filter(v => upper(v.name) === upper(root) && v.class === 'external')
      if (external.length !== 1 || external[0].type.definition !== 'base-type' ||
          upper(external[0].type.value) !== upper(identity.variable.type.value)) return null
      visible = external[0]
    } else {
      if (!listImpact.has(identity.list.name)) {
        if ((listImpact.size + 1) * count > 1000000) throw new Error('Graph GVL impact exceeds its limit')
        listImpact.set(identity.list.name, findGlobalVariableListReferences(identity.list.name, [pou]))
      }
      if (!listImpact.get(identity.list.name).byPou.has(pou.name)) return null
      // Expose only this native-verified member for the Editor's exact type
      // validator; do not insert fabricated declarations into the compiler.
      visible = { ...identity.variable, name: identity.name }
    }
    if (!validateVariableReference(identity.name, cached.type, [visible]).isValid) return null
    if (write && (identity.variable.flag === 'constant' || visible.flag === 'constant' ||
        identity.symbol.kind === 'constant' || upper(identity.list?.qualifier || '') === 'CONSTANT' ||
        /^%I/i.test(identity.variable.location || '') || /^%I/i.test(visible.location || ''))) return null
    return { v: { ...visible, name: identity.name }, global: true, globalName: identity.name }
  }
  const impacted = (binding, rung, node, elementType, connectionIndex) => {
    const v = binding.v
    if (!impactCache.has(v.name)) {
      if ((impactCache.size + 1) * count > 1000000) throw new Error('Graph global impact exceeds its limit')
      // Global-scope impact requires an exact external name. GVL member
      // names are qualified, so search that exact name within the verified
      // owner after native generated-root and member identity checks.
      impactCache.set(v.name, findAllReferencesToVariable(v.name, v.type, pou.name, [pou],
        ld ? [pou.body.value] : [], ld ? [] : [pou.body.value],
        v.name.includes('.') ? 'local' : 'global').references)
    }
    return impactCache.get(v.name).some(ref =>
      ref.pouName === pou.name && ref.editorType === (ld ? 'ladder' : 'fbd') &&
      ref.nodeId === node.id && (!ld || ref.rungId === rung.id) &&
      ref.elementType === elementType && ref.connectionIndex === connectionIndex)
  }
  return { resolve, impacted }
}

function directGlobalBindings(model, path, resolver) {
  const { pou, rungs } = model
  const ld = pou.body.language === 'ld'
  const bindings = []
  for (const rung of rungs) {
    for (const node of rung.nodes) {
      const data = node.data
      let role, elementType
      if (ld && ['contact', 'coil'].includes(node.type)) {
        const allowed = ['default', 'negated', 'risingEdge', 'fallingEdge']
        if (node.type === 'coil') allowed.push('set', 'reset')
        if (!allowed.includes(data?.variant) || typeof data.variable?.type?.value !== 'string' ||
            upper(data.variable.type.value) !== 'BOOL') continue
        role = node.type === 'contact' ? 'read' : 'write'
        elementType = node.type
      } else if (!ld && ['input-variable', 'output-variable'].includes(node.type) &&
          data?.variant === node.type) {
        role = node.type === 'input-variable' ? 'read' : 'write'
        elementType = 'variable'
      } else continue
      const binding = resolver.resolve(data.variable, role === 'write')
      if (binding && resolver.impacted(binding, rung, node, elementType)) {
        bindings.push({ path, name: binding.globalName, role, global: true, nodeId: node.id, rungId: rung.id })
      }
    }
  }
  return bindings
}

module.exports = { prepareGraphs, directVariableBindings, createGraphGlobalResolver, directGlobalBindings }

