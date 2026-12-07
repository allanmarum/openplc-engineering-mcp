/*
 * Thin, headless adapter over the installed, pinned OpenPLC source.
 * Input is JSON data only. No project paths, writes, dynamic operations,
 * code evaluation, or filesystem access to the agent's workspace.
 */
'use strict'

const fs = require('node:fs')
const path = require('node:path')
const { createRequire } = require('node:module')

function loadUpstream(root) {
  const upstream = createRequire(path.join(root, 'package.json'))
  upstream('ts-node').register({
    project: path.join(root, 'tsconfig.json'),
    transpileOnly: true,
  })
  const { compilerOptions } = upstream('./tsconfig.json')
  upstream('tsconfig-paths').register({ baseUrl: root, paths: compilerOptions.paths })
  return upstream
}

function main() {
  const upstream = loadUpstream(process.argv[2])
  const load = (name) => upstream('./src/frontend/utils/PLC/' + name)
  const request = JSON.parse(fs.readFileSync(0, 'utf8'))
  if (request.protocol !== 1 || typeof request.source !== 'string') {
    throw new Error('Invalid native bridge request')
  }
  switch (request.operation) {
    case 'parse_variables': {
      const result = load('variable-declarations').parseVariableDeclarations(request.source)
      if (result.errors.length) {
        throw new Error(result.errors.map(e => `line ${e.line}: ${e.message}`).join('; '))
      }
      return result.variables.map(v => ({
        name: v.name,
        class: v.class,
        type: v.type.value,
        location: v.location || null,
        initial_value: v.initialValue ?? null,
        documentation: v.documentation || null,
      }))
    }
    case 'parse_datatype': {
      if (typeof request.name !== 'string') throw new Error('Missing data type identity')
      const result = load('data-type-declarations').parseDataTypeFromText(request.source, request.name)
      if (result.error || !result.dataType) throw new Error(result.error || 'No data type returned')
      const dt = result.dataType
      switch (dt.derivation) {
        case 'enumerated':
          return { name: dt.name, kind: dt.derivation, values: dt.values.map(v => v.description),
            initial_value: dt.initialValue || null }
        case 'structure':
          return { name: dt.name, kind: dt.derivation, fields: dt.variable.map(v => ({
            name: v.name, type: v.type.value,
            initial_value: v.initialValue?.simpleValue?.value ?? null,
            documentation: v.documentation || null,
          })) }
        case 'array':
          return { name: dt.name, kind: dt.derivation, base_type: dt.baseType.value,
            dimensions: dt.dimensions.map(d => d.dimension), initial_value: dt.initialValue || null }
        default:
          throw new Error('Unsupported native data type representation')
      }
    }
    case 'roundtrip_datatype': {
      const result = load('data-type-declarations').parseDataTypeFromText(request.source, request.name)
      if (result.error || !result.dataType) throw new Error(result.error || 'No data type returned')
      return load('data-type-serializer').serializeDataTypeToText(result.dataType)
    }
    case 'roundtrip_pou': {
      const parser = load('pou-text-parser')
      const language = request.language
      const kind = request.kind
      const parse = ['st', 'il'].includes(language) ? parser.parseTextualPouFromString
        : ['ld', 'fbd'].includes(language) ? parser.parseGraphicalPouFromString
        : ['python', 'cpp'].includes(language) ? parser.parseHybridPouFromString : null
      if (!parse || !['program', 'function', 'function-block'].includes(kind)) {
        throw new Error('Unsupported native POU language or kind')
      }
      const pou = parse(request.source, language, kind)
      const serialized = load('pou-text-serializer').serializePouToText(pou)
      return { serialized, model: pou, reparsed: parse(serialized, language, kind) }
    }
    default:
      throw new Error('Unsupported native bridge operation')
  }
}

module.exports = { loadUpstream }

if (require.main === module) try {
  const result = main()
  process.stdout.write(JSON.stringify({ protocol: 1, ok: true, result }))
} catch (error) {
  process.stdout.write(JSON.stringify({ protocol: 1, ok: false, error: String(error.message || error) }))
  process.exitCode = 1
}
