/* Development evidence only; not an agent-accessible graphical editing tool. */
'use strict'

const { loadUpstream } = require('../src/openplc_engineering_mcp/openplc/native_bridge.cjs')
const upstream = loadUpstream(process.argv[2])
const parser = upstream('./src/frontend/utils/PLC/pou-text-parser')
const { serializePouToText } = upstream('./src/frontend/utils/PLC/pou-text-serializer')
const { buildRungFromSpec } = upstream('./src/frontend/store/slices/ladder/utils/rung-spec')
const { buildVariableNode } = upstream('./src/frontend/components/_atoms/graphical-editor/fbd/buildNodes')

const pou = parser.parseGraphicalPouFromString(
  'PROGRAM main\nVAR\n    enable : BOOL;\n    done : BOOL;\nEND_VAR\n\n{"name":"main","rungs":[]}\nEND_PROGRAM',
  'ld',
  'program',
)
const result = buildRungFromSpec({
  rungId: 'native-rung',
  spec: { elements: [
    { kind: 'contact', variable: 'enable' },
    { kind: 'coil', variable: 'done' },
  ] },
  variables: pou.interface.variables,
  resolveBlock: () => undefined,
})
if (!result.ok) throw new Error(result.errors.join('; '))
pou.body.value.rungs = [result.rung]
const source = serializePouToText(pou)
const reparsed = parser.parseGraphicalPouFromString(source, 'ld', 'program')
const input = buildVariableNode({ id: 'input', position: { x: 0, y: 0 }, variant: 'input-variable' })
const output = buildVariableNode({ id: 'output', position: { x: 200, y: 0 }, variant: 'output-variable' })
process.stdout.write(JSON.stringify({
  source, graph: reparsed.body.value,
  input: input.data.handles, output: output.data.handles,
}))
