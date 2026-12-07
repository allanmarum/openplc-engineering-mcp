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
  function declarations(source, validate = false) {
    const parser = load('variable-declarations')
    const result = parser.parseVariableDeclarations(source, validate ? parser.ELEMENTARY_TYPE_CONTEXT : {})
    if (result.errors.length) {
      throw new Error(result.errors.map(e => `line ${e.line}: ${e.message}`).join('; '))
    }
    if (validate) {
      const validation = upstream('./src/frontend/store/slices/project/validation/variables')
        .validateVariableSet(result.variables)
      if (!validation.ok) throw new Error(validation.errors.map(e => e.message).join('; '))
    }
    return result.variables
  }

  function identity(name, kind, language) {
    const [legal, reason] = upstream('./src/frontend/utils/keywords').isLegalIdentifier(name)
    if (!legal) throw new Error(`Invalid POU name: ${name} ${reason}`)
    const extensions = load('pou-file-extensions')
    return { folder: extensions.getFolderFromPouType(kind), extension: extensions.getExtensionFromLanguage(language) }
  }

  function libraryCatalog(archive) {
    const library = upstream('./src/frontend/utils/stlib-to-system-library').stlibToSystemLibrary(archive)
    const resolvePins = load('function-block-pins').resolveFunctionBlockPins
    return library.pous.map(pou => ({
      name: pou.name,
      kind: pou.type,
      library: library.name,
      pins: (pou.type === 'function-block'
        ? resolvePins(pou.name, [], [archive.manifest])
        : pou.variables).map(pin => ({ name: pin.name, class: pin.class, type: pin.type.value })),
    }))
  }

  switch (request.operation) {
    case 'project_model':
      return require('./native_project.cjs').inspectProject(upstream, request)
    case 'build_graph': {
      identity(request.name, request.kind, request.language)
      const variables = request.source.trim() ? declarations(request.source, true) : []
      return require('./native_graph.cjs').buildGraph(upstream, process.argv[2], request, variables)
    }
    case 'builtin_catalog': {
      const parseArchive = upstream('./src/backend/shared/library/parse-stlib-archive').parseStlibArchive
      const { BASE_TYPE_NAMES } = upstream('./src/frontend/utils/iec-types-registry')
      const { builtinFunctions } = upstream('./src/frontend/utils/keywords')
      const directory = path.join(process.argv[2], 'node_modules', 'strucpp', 'libs')
      const functions = Object.create(null)
      const function_blocks = Object.create(null)
      for (const file of fs.readdirSync(directory).sort()) {
        if (!file.endsWith('.stlib')) continue
        const archive = parseArchive(fs.readFileSync(path.join(directory, file), 'utf8'))
        if (!archive.manifest.isBuiltin) continue
        for (const pou of libraryCatalog(archive)) {
          const index = pou.kind === 'function-block' ? function_blocks : functions
          if (!Object.hasOwn(index, pou.name)) index[pou.name] = []
          index[pou.name].push({ library: pou.library, pins: pou.pins })
        }
      }
      for (const name of builtinFunctions) {
        if (!Object.hasOwn(function_blocks, name) && !Object.hasOwn(functions, name)) functions[name] = []
      }
      return { elementary_types: BASE_TYPE_NAMES, functions, function_blocks }
    }
    case 'library_catalog': {
      const archive = upstream('./src/backend/shared/library/parse-stlib-archive').parseStlibArchive(request.source)
      return { name: archive.manifest.name, version: archive.manifest.version, pous: libraryCatalog(archive) }
    }
    case 'pou_identity':
      return identity(request.source, request.kind, request.language)
    case 'validate_declarations':
      declarations(request.source, true)
      return true
    case 'serialize_pou': {
      const { name, kind, language, return_type, documentation, body } = request
      identity(name, kind, language)
      const native = upstream('./src/frontend/store/slices/shared/utils')
        .createPouObject({ type: kind, name, language })
      const variables = request.source.trim() ? declarations(request.source, true) : []
      const model = {
        name, pouType: kind,
        interface: { variables, ...(kind === 'function' ? { returnType: return_type } : {}) },
        documentation,
        variablesText: request.source,
        body: native.data.body,
      }
      if (['ld', 'fbd'].includes(language)) {
        if (body !== '') {
          const graph = JSON.parse(body)
          if (!load('pou-text-parser').isGraphicalBodyShape(graph, language)) {
            throw new Error('Invalid native graphical body shape')
          }
          model.body.value = graph
        }
      } else {
        model.body.value = body
      }
      return load('pou-text-serializer').serializePouToText(model)
    }
    case 'parse_graphical_body': {
      const graph = JSON.parse(request.source)
      if (!['ld', 'fbd'].includes(request.language)
          || !load('pou-text-parser').isGraphicalBodyShape(graph, request.language)) {
        throw new Error('Invalid native graphical body shape')
      }
      return graph
    }
    case 'parse_variables': {
      return declarations(request.source).map(v => ({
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
