/* Scoped native configuration generation for semantic navigation only. */
'use strict'

const { readGlobalModels, readGvlModels, inspectExecution } = require('./native_configuration.cjs')

const upper = name => name.toUpperCase()
const identifier = value => typeof value === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(value)
const unique = names => new Set(names.map(upper)).size === names.length
const chunks = values => values.map(value => value[0]).join('')

// Reuse the Editor's schema -> build IR and its actual configuration/type
// emitters. Do not generate any user POU body, write files or call a compiler
// backend. Generated externals are inserted at a complete line boundary so
// persisted source positions are still exact. This scoped path deliberately
// excludes complex configuration declarations and expression initializers.
function prepareContext(upstream, schemas, resource, lists, expected) {
  const globals = readGlobalModels(schemas, resource).map(v => v.native)
  const gvls = readGvlModels(schemas, lists).map(v => v.native)
  if (!globals.length && !gvls.length) return null
  const unsupported = reason => ({ unsupported: reason })
  const simple = v => identifier(v.name) && v.type.definition === 'base-type' &&
    identifier(v.type.value) &&
    (!v.location || /^%[A-Za-z0-9.]+$/.test(v.location)) &&
    (!v.initialValue || /^(?:TRUE|FALSE|[+-]?\d+(?:\.\d+)?)$/i.test(v.initialValue))
  if (!globals.every(simple) ||
      !gvls.every(list => identifier(list.name) && list.variables.every(simple) &&
        unique(list.variables.map(v => v.name)))) {
    return unsupported('Complex or malformed configuration variable shape')
  }
  const { globalVariableListTypeName } =
    upstream('./src/frontend/utils/PLC/global-variable-list-serializer')
  const nonempty = gvls.filter(list => list.variables.length)
  const names = [...globals.map(v => v.name), ...gvls.map(list => list.name),
    ...nonempty.map(list => globalVariableListTypeName(list.name)), ...expected.map(p => p.name)]
  if (!unique(names)) return unsupported('Ambiguous configuration or POU identity')
  const execution = inspectExecution(schemas, resource)
  // Reject raw strings that could introduce additional IEC statements when
  // emitted. The analyzer subsequently validates the generated configuration.
  const tasks = resource.tasks ?? []
  const instances = resource.instances ?? []
  if (!execution.tasks.every(t => identifier(t.name)) ||
      !tasks.every(t => typeof t.interval === 'string' && /^[A-Za-z0-9_#%+.: -]*$/.test(t.interval)) ||
      !execution.program_instances.every(i => identifier(i.name) && identifier(i.program) &&
        (!i.task || identifier(i.task))) ||
      !unique(tasks.map(t => t.name)) || !unique(instances.map(i => i.name)) ||
      instances.some(i => (i.task && !tasks.some(t => t.name === i.task)) ||
        !expected.some(p => p.kind === 'program' && upper(p.name) === upper(i.program)))) {
    return unsupported('Complex or ambiguous execution configuration')
  }
  const parseVariables = upstream('./src/frontend/utils/generate-iec-string-to-variables')
    .parseIecStringToVariables
  const generateDeclarations = upstream('./src/frontend/utils/generate-iec-variables-to-string')
    .generateIecVariablesToString
  const pous = expected.map(p => ({
    type: p.kind,
    data: {
      name: p.name, language: p.language, documentation: p.documentation,
      variables: p.declarations.trim() ? parseVariables(p.declarations) : [],
      body: { language: p.language, value: p.body },
      ...(p.kind === 'function' ? { returnType: p.returnType } : {}),
    },
  }))
  const ir = upstream('./src/backend/shared/transpilers/st-transpiler/from-schema').fromSchemaShape({
    pous, dataTypes: [], globalVariableLists: gvls, libraries: [],
    configuration: { resource: { tasks, instances, globalVariables: globals } },
  })
  const prefixByPath = new Map()
  const graphExternals = new Map()
  for (let i = 0; i < pous.length; i++) {
    const p = expected[i]
    const declared = pous[i].data.variables
    const extras = ir.pous[i].interface.variables.slice(declared.length)
    if (!extras.length) continue
    // Keep native duplicate/shadowing behaviour conservative; an existing
    // local/external with that root must not be silently replaced or merged.
    if (!unique([...declared, ...extras].map(v => v.name)) ||
        extras.some(v => v.class !== 'external' || !identifier(v.name) ||
          v.type.definition !== 'derived' || !identifier(v.type.value)) ||
        p.kind === 'function') {
      return unsupported('GVL external is ambiguous or outside supported POU scope')
    }
    const text = generateDeclarations(extras) + '\n'
    if (p.language === 'st') {
      prefixByPath.set(p.path, { prefix: p.documentation + p.header + p.declarations, text })
    } else graphExternals.set(p.path, text)
  }
  const generatedTypes = chunks(upstream('./src/backend/shared/transpilers/st-transpiler/emit/data-types')
    .generateDataTypes(ir))
  const generatedConfig = chunks(upstream('./src/backend/shared/transpilers/st-transpiler/emit/configuration')
    .generateConfigurations(ir))
  const generatedBytes = Buffer.byteLength(generatedTypes) + Buffer.byteLength(generatedConfig) +
    [...prefixByPath.values()].reduce((total, entry) => total + Buffer.byteLength(entry.text), 0) +
    [...graphExternals.values()].reduce((total, text) => total + Buffer.byteLength(text), 0)
  if (generatedBytes > 1024 * 1024) return unsupported('Generated semantic context exceeds the size limit')
  return { globals, gvls: nonempty, prefixByPath, graphExternals, generatedTypes, generatedConfig,
    expectedGlobals: new Map(ir.configuration.globalVariables.map(v => [upper(v.name), v])),
    typeName: globalVariableListTypeName }
}

// The compiler project-model builder validates VAR_EXTERNAL against
// CONFIGURATION VAR_GLOBAL. Check the generated model independently against
// persisted metadata identities, including each synthetic backing struct.
// An analyzer's replacement of duplicate type names is never proof.
function validateContext(context, result) {
  if (!context) return null
  const { ast, symbolTables, projectModel } = result
  const unsupported = reason => ({ unsupported: reason })
  if (!projectModel || ast.configurations.length !== 1 || ast.globalVarBlocks.length ||
      projectModel.configurations.length !== 1) return unsupported('Native configuration identity mismatch')
  const names = [...ast.types.map(t => t.name), ...ast.interfaces.map(t => t.name),
    ...ast.programs.map(p => p.name), ...ast.functions.map(p => p.name),
    ...ast.functionBlocks.map(p => p.name), ...context.expectedGlobals.keys()]
  if (!unique(names)) return unsupported('Native configuration or type identity collision')
  const vars = projectModel.configurations[0].globalVars
  if (vars.length !== context.expectedGlobals.size || !unique(vars.map(v => v.name)) ||
      vars.some(v => {
        const expected = context.expectedGlobals.get(upper(v.name))
        return !expected || upper(v.typeName) !== upper(expected.type.value)
      })) return unsupported('Native configuration variables differ from stored declarations')
  const gvls = new Map()
  for (const list of context.gvls) {
    const name = context.typeName(list.name)
    const types = ast.types.filter(t => upper(t.name) === upper(name))
    if (types.length !== 1 || types[0].definition.kind !== 'StructDefinition' ||
        symbolTables.lookupType(name)?.declaration !== types[0]) {
      return unsupported('Native GVL backing type is absent or ambiguous')
    }
    const fields = types[0].definition.fields.flatMap(d => d.names.map(n => [upper(n), d.type.name]))
    if (fields.length !== list.variables.length ||
        !unique(fields.map(f => f[0])) ||
        list.variables.some(v => !fields.some(f => f[0] === upper(v.name) && upper(f[1]) === upper(v.type.value)))) {
      return unsupported('Native GVL backing type differs from stored members')
    }
    gvls.set(upper(list.name), list)
  }
  const globals = new Map(context.globals.map(v => [upper(v.name), v]))
  return { globals, gvls, typeName: context.typeName, projectModel }
}

// Native type-checking alone cannot establish global identity: a same-named
// local may be in scope. Require a real owner VAR_EXTERNAL symbol, native
// model validation of that exact external, and one matching metadata member.
function resolveGlobalDeclaration(context, owner, scope, root, field = null) {
  if (!context || owner.kind === 'FunctionDeclaration' || !identifier(root) ||
      (field !== null && !identifier(field))) return null
  const symbol = scope.lookupLocal(root)
  if (!symbol || symbol.kind !== 'variable' || !symbol.isExternal || symbol.isGlobal) return null
  const decl = symbol.declaration
  if (!owner.varBlocks.some(block => block.blockType === 'VAR_EXTERNAL' && block.declarations.includes(decl)) ||
      decl.type.isReference || decl.type.referenceKind !== 'none' || decl.type.arrayDimensions ||
      decl.type.elementTypeName || decl.type.inlineDefinition) return null
  const model = owner.kind === 'ProgramDeclaration' ? context.projectModel.programs : context.projectModel.functionBlocks
  const ownerModel = [...model.values()].find(p => upper(p.name) === upper(owner.name))
  const externals = ownerModel?.varExternal.filter(v => upper(v.name) === upper(root)) ?? []
  if (externals.length !== 1 || upper(externals[0].typeName) !== upper(decl.type.name)) return null
  const global = context.globals.get(upper(root))
  if (global && field === null && upper(global.type.value) === upper(decl.type.name)) {
    return { name: global.name, variable: global, symbol }
  }
  const list = context.gvls.get(upper(root))
  if (!list || field === null || upper(context.typeName(list.name)) !== upper(decl.type.name)) return null
  const member = list.variables.find(v => upper(v.name) === upper(field))
  return member ? { name: list.name + '.' + member.name, variable: member, list, symbol } : null
}

function bindGlobal(context, owner, scope, node) {
  if (!context || node.kind !== 'VariableExpression' ||
      !node.resolvedType || node.instancePath || node.typedLiteral || node.isDereference ||
      node.subscripts.length) return null
  const steps = node.accessChain ?? []
  if (!node.fieldAccess.length && !steps.length) {
    return resolveGlobalDeclaration(context, owner, scope, node.name)?.name ?? null
  }
  if (steps.length !== 1 || steps[0].kind !== 'field' || node.fieldAccess.length !== 1) return null
  return resolveGlobalDeclaration(context, owner, scope, node.name, steps[0].name)?.name ?? null
}

module.exports = { prepareContext, validateContext, bindGlobal, resolveGlobalDeclaration }
