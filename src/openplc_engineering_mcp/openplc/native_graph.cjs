/*
 * Domain graph requests are data, never caller-supplied React Flow nodes.
 * Delegate node/rung construction, pin geometry, layout and schemas to OpenPLC.
 * The deliberately limited authoring subset uses declared local/interface
 * variables and concrete IEC standard FB signatures, not arbitrary graph JSON.
 */
'use strict'

const fs = require('node:fs')
const path = require('node:path')
const fail = message => { throw new Error(message) }
const object = (value, required, optional = []) => {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || required.some(key => !Object.hasOwn(value, key))
      || Object.keys(value).some(key => !required.includes(key) && !optional.includes(key))) {
    fail('Invalid graph spec fields; expected ' + required.concat(optional).join(', '))
  }
}
const array = (value, max, label) => {
  if (!Array.isArray(value) || value.length > max) fail('Invalid or oversized ' + label)
  return value
}
const identifier = value => {
  if (typeof value !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(value)) {
    fail('Graph identifiers must be plain IEC identifiers')
  }
  return value
}
const text = value => {
  if (typeof value !== 'string' || value.length > 2000) fail('Invalid graph comment')
  return value
}

function buildGraph(upstream, root, request, variables) {
  const spec = JSON.parse(request.spec)
  const { language, name, kind } = request
  const { validateVariableType } = upstream('./src/frontend/utils/PLC/validate-variable-type')
  const { isBaseTypeName } = upstream('./src/frontend/utils/iec-types-registry')
  const schemas = upstream('./src/middleware/shared/ports/flow-schemas')
  const find = name => variables.find(v => v.name.toLowerCase() === identifier(name).toLowerCase())
  const writable = v => ['local', 'output', 'inOut', 'temp'].includes(v.class)
    && v.flag !== 'constant' && !/^%I/i.test(v.location || '')
  const variable = (name, write = false, type = null) => {
    const v = find(name)
    if (!v || !isBaseTypeName(v.type.value)) fail('Declared elementary variable required: ' + name)
    if (write && !writable(v)) fail('Variable is not writable: ' + name)
    if (type && !validateVariableType(v.type.value, type).isValid) fail('Incompatible type for ' + name)
    return v
  }
  let standard
  const block = type => {
    identifier(type)
    if (!standard) {
      const parse = upstream('./src/backend/shared/library/parse-stlib-archive').parseStlibArchive
      const archive = parse(fs.readFileSync(path.join(root, 'node_modules/strucpp/libs/iec-standard-fb.stlib'), 'utf8'))
      standard = upstream('./src/frontend/utils/stlib-to-system-library').stlibToSystemLibrary(archive).pous
    }
    const b = standard.find(p => p.type === 'function-block' && p.name.toLowerCase() === type.toLowerCase())
    if (!b || b.variables.some(p => !['input', 'output'].includes(p.class) || p.type.definition !== 'base-type')) {
      fail('Only concrete IEC standard function blocks are supported: ' + type)
    }
    const { body, language, ...variant } = b
    return variant
  }
  const usedInstances = new Set()
  const instance = (name, variant) => {
    if (kind === 'function') fail('Function block instances are not supported inside Functions')
    const v = find(name)
    if (!v || v.class !== 'local' || v.flag === 'constant'
        || v.type.value.toLowerCase() !== variant.name.toLowerCase()) {
      fail('Declared local instance of ' + variant.name + ' required: ' + name)
    }
    if (usedInstances.has(v.name.toLowerCase())) fail('Repeated function block instance: ' + name)
    usedInstances.add(v.name.toLowerCase())
    return { ...v, type: { definition: 'derived', value: variant.name } }
  }

  if (language === 'ld') {
    object(spec, ['rungs'])
    const { buildRungFromSpec } = upstream('./src/frontend/store/slices/ladder/utils/rung-spec')
    const variants = new Map()
    const rungs = array(spec.rungs, 64, 'rungs').map((rung, i) => {
      object(rung, ['elements'], ['comment'])
      const elements = array(rung.elements, 64, 'rung elements').map(element => {
        if (element?.kind === 'contact' || element?.kind === 'coil') {
          object(element, ['kind', 'variable'], ['variant'])
          const allowed = ['default', 'negated', 'risingEdge', 'fallingEdge']
          if (element.kind === 'coil') allowed.push('set', 'reset')
          const variant = element.variant ?? 'default'
          if (!allowed.includes(variant)) fail('Unsupported ladder variant: ' + variant)
          const v = variable(element.variable, element.kind === 'coil', 'BOOL')
          return { kind: element.kind, variable: v.name, variant }
        }
        object(element, ['kind', 'block_type', 'instance_name'], ['pins'])
        if (element.kind !== 'block') fail('Unsupported ladder element')
        const variant = block(element.block_type)
        const v = instance(element.instance_name, variant)
        const inputs = variant.variables.filter(p => p.class === 'input')
        const outputs = variant.variables.filter(p => p.class === 'output')
        if (inputs[0]?.type.value !== 'BOOL' || outputs[0]?.type.value !== 'BOOL') {
          fail('Ladder block rail pins must be BOOL')
        }
        const railPins = [inputs[0].name, outputs[0].name]
        const seen = new Set()
        const pins = array(element.pins ?? [], 32, 'block pins').map(binding => {
          object(binding, ['pin', 'variable'])
          const pin = variant.variables.find(p => p.name === binding.pin)
          if (!pin || railPins.includes(pin.name) || seen.has(pin.name)) fail('Invalid or repeated ladder pin')
          seen.add(pin.name)
          return { pin: pin.name, variable: variable(binding.variable, pin.class === 'output', pin.type.value).name }
        })
        if (inputs.slice(1).some(pin => !seen.has(pin.name))) fail('Every non-rail input must be bound')
        variants.set(variant.name, variant)
        // The native rung factory expects a derived-type variable for instances.
        variables = variables.map(existing => existing.name === v.name ? v : existing)
        return { kind: 'block', blockType: variant.name, instanceName: v.name, pins }
      })
      if (!elements.length || elements.at(-1).kind !== 'coil'
          || elements.slice(0, -1).some(e => e.kind === 'coil')) {
        fail('Each supported serial rung must end in one coil')
      }
      const result = buildRungFromSpec({
        rungId: 'mcp-rung-' + (i + 1),
        spec: { comment: text(rung.comment ?? ''), elements },
        variables, resolveBlock: name => variants.get(name),
      })
      if (!result.ok) fail(result.errors.join('; '))
      return result.rung
    })
    const graph = { name, rungs }
    schemas.zodLadderFlowSchema.parse(graph)
    return graph
  }

  if (language !== 'fbd') fail('Graph specs require LD or FBD')
  object(spec, ['nodes', 'edges'], ['comment'])
  const { buildVariableNode, buildBlockNode } =
    upstream('./src/frontend/components/_atoms/graphical-editor/fbd/buildNodes')
  const { addEdge } = upstream('@xyflow/react')
  const nodes = new Map()
  const definitions = array(spec.nodes, 128, 'FBD nodes')
  const writers = new Set()
  for (const n of definitions) {
    identifier(n?.id)
    if (nodes.has(n.id)) fail('Duplicate node id: ' + n.id)
    let v, variant
    if (n.kind === 'input-variable' || n.kind === 'output-variable') {
      object(n, ['id', 'kind', 'variable'])
      v = variable(n.variable, n.kind === 'output-variable')
      if (n.kind === 'output-variable') {
        if (writers.has(v.name.toLowerCase())) fail('Multiple outputs write ' + v.name)
        writers.add(v.name.toLowerCase())
      }
    } else {
      object(n, ['id', 'kind', 'block_type', 'instance_name'])
      if (n.kind !== 'block') fail('Unsupported FBD node kind')
      variant = block(n.block_type)
      v = instance(n.instance_name, variant)
    }
    const ports = new Map()
    if (variant) {
      for (const p of variant.variables) ports.set(p.name, { direction: p.class, type: p.type.value })
    } else {
      const input = n.kind === 'input-variable'
      ports.set(input ? 'output-variable' : 'input-variable',
        { direction: input ? 'output' : 'input', type: v.type.value })
    }
    nodes.set(n.id, { n, v, variant, ports, outgoing: [], incoming: 0, level: 0 })
  }
  const drivers = new Set()
  const connections = array(spec.edges, 256, 'FBD edges').map(e => {
    object(e, ['source', 'source_port', 'target', 'target_port'])
    const source = nodes.get(e.source), target = nodes.get(e.target)
    const out = source?.ports.get(e.source_port), input = target?.ports.get(e.target_port)
    if (!out || !input || out.direction !== 'output' || input.direction !== 'input') {
      fail('Unknown node or invalid port direction')
    }
    if (!validateVariableType(out.type, input.type).isValid) fail('Incompatible FBD port types')
    const driver = e.target + ':' + e.target_port
    if (drivers.has(driver)) fail('Multiple drivers for ' + driver)
    drivers.add(driver)
    source.outgoing.push(target)
    target.incoming += 1
    return e
  })
  for (const [id, node] of nodes) {
    for (const [port, meta] of node.ports) {
      if (meta.direction === 'input' && !drivers.has(id + ':' + port)) fail('Unconnected input ' + id + ':' + port)
    }
    if (!node.incoming && !node.outgoing.length) fail('Isolated FBD node: ' + id)
  }
  // Restrict authoring to acyclic data flow, lay out in topological order.
  const queue = [...nodes.values()].filter(n => n.incoming === 0)
  const ordered = []
  while (queue.length) {
    const node = queue.shift()
    ordered.push(node)
    for (const target of node.outgoing) {
      target.level = Math.max(target.level, node.level + 1)
      if (--target.incoming === 0) queue.push(target)
    }
  }
  if (ordered.length !== nodes.size) fail('Cyclic FBD connections are not supported')
  const rows = new Map()
  const built = ordered.map(({ n, v, variant, level }) => {
    const row = rows.get(level) ?? 0
    rows.set(level, row + 1)
    const position = { x: level * 420, y: row * 320 }
    const node = variant
      ? buildBlockNode({ id: n.id, position, variant })
      : buildVariableNode({ id: n.id, position, variant: n.kind })
    node.data.variable = v
    node.selected = false
    return node
  })
  let edges = []
  for (const e of connections) {
    const source = built.find(n => n.id === e.source), target = built.find(n => n.id === e.target)
    if (!source.data.handles.some(h => h.id === e.source_port && h.type === 'source')
        || !target.data.handles.some(h => h.id === e.target_port && h.type === 'target')) {
      fail('Connection does not match native handles')
    }
    edges = addEdge({
      id: 'mcp-edge-' + (edges.length + 1),
      source: e.source, sourceHandle: e.source_port,
      target: e.target, targetHandle: e.target_port,
    }, edges)
  }
  const graph = { name, rung: { comment: text(spec.comment ?? ''), nodes: built, edges } }
  schemas.zodFBDFlowSchema.parse(graph)
  return graph
}

module.exports = { buildGraph }
