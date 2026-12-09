/* Read-only native project model projection. No user paths or device connections. */
'use strict'

const { isDeepStrictEqual } = require('node:util')
const { inspectPouHeader, projectVariable, projectDatatype } = require('./native_inspection.cjs')
const { libraryReferences, projectCallableSignatures } = require('./native_catalog.cjs')
const { inspectExecution, inspectGlobals, inspectGvls, inspectIO, projectCommunication } = require('./native_configuration.cjs')

// The native semantic analyzer does not execute or generate program code.
// Restrict the input to a self-contained ST source set; translating other
// languages, configurations or libraries here would invent compilation semantics.
function semanticEvidence(upstream, raw, data, query, limit) {
  const resource = data.configurations.resource
  if (data.pous.some(p => p.body.language !== 'st') ||
      resource.globalVariables.length || data.globalVariableLists.length || data.libraries.length) {
    return { status: 'unsupported', reason: 'Semantic probe requires ST-only POUs and no external globals, GVLs or optional libraries' }
  }
  const sources = [...raw.dataTypeFiles, ...raw.pouFiles]
  if (!sources.length) return { status: 'unsupported', reason: 'No ST sources' }
  const locations = []
  let line = 1
  const source = sources.map(file => {
    const text = file.content.replace(/\r\n/g, '\n')
    const lines = text.split('\n').length
    locations.push({ path: file.relativePath, first: line, last: line + lines - 1 })
    line += lines
    return text
  }).join('\n')
  const { analyze, collectReferences } = upstream('strucpp')
  const result = analyze(source)
  const locate = span => {
    if (!span) return null
    const location = locations.find(f => span.startLine >= f.first && span.startLine <= f.last)
    if (!location) return null
    return { path: location.path, line: span.startLine - location.first + 1, column: span.startCol }
  }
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
  const result = search(data, request.query, {
    caseSensitive: false, regularExpression: false, elementFilters: [],
  })
  if (!result.ok) throw new Error('Native project search failed')
  const limit = 250
  const evidence = {
    scope: 'whole_project', total_matches: result.matches.length,
    matches: result.matches.slice(0, limit), truncated: result.matches.length > limit,
    type_references: [], global_variable_list_references: null,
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
  evidence.semantic = semanticEvidence(upstream, raw, data, request.query, limit)
  return { ...projection, evidence }
}

module.exports = { inspectProject }
