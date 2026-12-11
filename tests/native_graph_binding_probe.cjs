/* Development fixture only: use the actual pinned LD/FBD builders. */
'use strict'

const { loadUpstream } = require('../src/openplc_engineering_mcp/openplc/native_bridge.cjs')
const upstream = loadUpstream(process.argv[2])
const [language, kind, typeName] = process.argv.slice(3)
const { parseGraphicalPouFromString } = upstream('./src/frontend/utils/PLC/pou-text-parser')
const { serializePouToText } = upstream('./src/frontend/utils/PLC/pou-text-serializer')
const { parseIecStringToVariables } = upstream('./src/frontend/utils/generate-iec-string-to-variables')
const fb = kind === 'function-block'
const inputName = fb ? 'Enable' : 'flagIn'
const outputName = fb ? 'Running' : 'OUT'
const declarations = 'VAR\n    sourceFlag : BOOL;\n    sinkFlag : BOOL;\n' +
  (fb ? '    blockUnit : ' + typeName + ';\n' : '') + 'END_VAR\n'
const empty = language === 'ld' ? { name: 'GraphCaller', rungs: [] }
  : { name: 'GraphCaller', rung: { comment: '', nodes: [], edges: [] } }
const pou = parseGraphicalPouFromString(
  'PROGRAM GraphCaller\n' + declarations + '\n' + JSON.stringify(empty) + '\nEND_PROGRAM\n',
  language, 'program',
)
const variables = pou.interface.variables.map(v => v.name === 'blockUnit'
  ? { ...v, type: { definition: 'derived', value: typeName } } : v)
const variant = { name: typeName, type: kind,
  variables: parseIecStringToVariables('VAR_INPUT\n    ' + inputName + ' : BOOL;\nEND_VAR\n' +
    'VAR_OUTPUT\n    ' + outputName + ' : BOOL;\nEND_VAR\n') }
if (language === 'ld') {
  const { buildRungFromSpec } = upstream('./src/frontend/store/slices/ladder/utils/rung-spec')
  const result = buildRungFromSpec({
    rungId: 'native-binding-rung',
    spec: { elements: [
      { kind: 'contact', variable: 'sourceFlag' },
      { kind: 'block', blockType: typeName, ...(fb ? { instanceName: 'blockUnit' } : {}) },
      { kind: 'coil', variable: 'sinkFlag' },
    ] },
    variables, resolveBlock: () => variant,
  })
  if (!result.ok) throw new Error(result.errors.join('; '))
  pou.body.value.rungs = [result.rung]
} else {
  const { buildBlockNode, buildVariableNode } =
    upstream('./src/frontend/components/_atoms/graphical-editor/fbd/buildNodes')
  const input = buildVariableNode({ id: 'input', position: { x: 0, y: 0 }, variant: 'input-variable' })
  const block = buildBlockNode({ id: 'block', position: { x: 250, y: 0 }, variant })
  const output = buildVariableNode({ id: 'output', position: { x: 500, y: 0 }, variant: 'output-variable' })
  input.data.variable = variables.find(v => v.name === 'sourceFlag')
  output.data.variable = variables.find(v => v.name === 'sinkFlag')
  if (fb) block.data.variable = variables.find(v => v.name === 'blockUnit')
  const { addEdge } = upstream('@xyflow/react')
  const edges = addEdge({ id: 'input-edge', source: input.id, sourceHandle: 'output-variable',
    target: block.id, targetHandle: inputName }, [])
  pou.body.value.rung.nodes = [input, block, output]
  pou.body.value.rung.edges = addEdge({ id: 'output-edge', source: block.id, sourceHandle: outputName,
    target: output.id, targetHandle: 'input-variable' }, edges)
}
process.stdout.write(serializePouToText(pou))
