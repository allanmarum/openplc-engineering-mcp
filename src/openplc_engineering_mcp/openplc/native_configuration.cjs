/* Scoped persisted configuration inspection using the pinned Editor schemas. */
'use strict'

function object(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function array(value, label) {
  if (!Array.isArray(value)) throw new Error(label + ' must be an array')
  return value
}

function parsed(schema, value, label) {
  const result = schema.safeParse(value)
  if (result.success) return result.data
  // Do not echo configuration values, credentials or arbitrary native diagnostics.
  const path = result.error.issues[0]?.path || []
  throw new Error(label + (path.length ? '.' + path.join('.') : '') + ' must be valid under the native OpenPLC schema')
}

function optionalText(value) {
  return value == null ? null : value.trim() || null
}

function projectExecution(resource) {
  return {
    tasks: resource.tasks.map(task => ({
      name: task.name, triggering: task.triggering,
      interval: task.triggering === 'Cyclic' ? task.interval : null, priority: task.priority,
    })),
    program_instances: resource.instances.map(instance => ({
      name: instance.name, task: instance.task, program: instance.program,
    })),
  }
}

function inspectExecution(schemas, resource) {
  const tasks = array(resource.tasks === undefined ? [] : resource.tasks, 'project.json execution tasks')
  const instances = array(resource.instances === undefined ? [] : resource.instances, 'project.json program instances')
  return projectExecution({
    tasks: tasks.map((task, index) => {
      // The public MCP priority is an integer; upstream currently uses z.number().
      const model = parsed(schemas.PLCTaskSchema, task, 'project.json execution task ' + index)
      if (!Number.isSafeInteger(model.priority)) {
        throw new Error('project.json execution task ' + index + '.priority must be an integer')
      }
      return model
    }),
    instances: instances.map((instance, index) =>
      parsed(schemas.PLCInstanceSchema, instance, 'project.json program instance ' + index)),
  })
}

function variableInput(value, label) {
  if (!object(value)) throw new Error(label + ' is not an object')
  if (typeof value.name !== 'string' || !value.name.trim()) throw new Error(label + ' is missing a name')
  if (!object(value.type)) throw new Error(label + ': declared type must be an object')
  if (typeof value.type.value !== 'string' || !value.type.value.trim()) {
    throw new Error(label + ': project variable is missing a declared type')
  }
  // Existing scoped reads allow omitted/empty optional display fields.
  return { ...value, name: value.name.trim(), type: { ...value.type, value: value.type.value.trim() },
    location: value.location ?? '', documentation: value.documentation ?? '' }
}

function projectGlobal(variable, declared = variable.type.value) {
  return {
    name: variable.name.trim(), class: 'global', type: declared.trim(),
    location: optionalText(variable.location), initial_value: optionalText(variable.initialValue),
    documentation: optionalText(variable.documentation),
  }
}

function readGlobalModels(schemas, resource) {
  const values = array(resource.globalVariables === undefined ? [] : resource.globalVariables,
    'project.json global variables')
  const schema = schemas.PLCConfigurationSchema.shape.resource.shape.globalVariables.element
  return values.map((value, index) => {
    const label = 'global variable at index ' + index
    const input = variableInput(value, label)
    const native = parsed(schema, input, label)
    // Base-type validation may canonicalize casing. The public field is the stored declared text.
    return { native, declared: input.type.value }
  })
}

function inspectGlobals(schemas, resource) {
  return readGlobalModels(schemas, resource).map(v => projectGlobal(v.native, v.declared))
}

function readGvlModels(schemas, lists) {
  return array(lists, 'project.json data.globalVariableLists').map((entry, index) => {
    const label = 'global variable list at index ' + index
    if (!object(entry)) throw new Error(label + ' is not an object')
    if (typeof entry.name !== 'string' || !entry.name.trim()) throw new Error(label + ' is missing a name')
    const members = array(entry.variables ?? [], 'global variable list "' + entry.name.trim() + '" variables')
    const variables = members.map((v, i) => variableInput(v, label + ' member ' + i))
    const model = parsed(schemas.PLCGlobalVariableListSchema, { ...entry, variables }, label)
    return { native: { ...model, name: model.name.trim() }, declared: variables.map(v => v.type.value) }
  })
}

function inspectGvls(schemas, lists) {
  return readGvlModels(schemas, lists).map(({ native, declared }) => ({
    name: native.name, qualifier: native.qualifier || null, documentation: native.documentation || null,
    variables: native.variables.map((v, i) => projectGlobal(v, declared[i])),
  }))
}

function projectIO(configuration, mapping) {
  const board = configuration.deviceBoard
  return {
    device_board: board,
    io_points: (Object.hasOwn(mapping, board) ? mapping[board] : []).map(pin => ({
      pin: pin.pin, pin_type: pin.pinType, address: pin.address, alias: pin.alias ?? null,
    })),
  }
}

function inspectIO(upstream, configuration, mapping) {
  const { deviceConfigurationSchema, devicePinSchema } = upstream('./src/backend/shared/types/PLC/devices')
  if (!object(configuration)) throw new Error('devices/configuration.json must contain a JSON object')
  // Only the stored selected board is in the public contract; unrelated device fields
  // are intentionally not interpreted by scoped inspection.
  const boardResult = deviceConfigurationSchema.pick({ deviceBoard: true }).safeParse(configuration)
  if (!boardResult.success) throw new Error('devices/configuration.json deviceBoard must be a string')
  const board = boardResult.data
  if (Array.isArray(mapping)) {
    throw new Error('Unsupported OpenPLC project format: devices/pin-mapping.json must use per-board mappings')
  }
  if (!object(mapping)) throw new Error('devices/pin-mapping.json must contain a per-board JSON object')
  const native = Object.create(null)
  for (const [name, pins] of Object.entries(mapping)) {
    const label = 'devices/pin-mapping.json board "' + name + '"'
    if (!Array.isArray(pins)) throw new Error(label + ' must contain an array')
    native[name] = pins.map((pin, index) => {
      const prefix = label + ' pin ' + index
      if (!object(pin)) throw new Error(prefix + ' must be an object')
      // The native schema has a legacy name-to-alias preprocessor. Do not enable it.
      if (Object.hasOwn(pin, 'name') && !Object.hasOwn(pin, 'alias')) {
        throw new Error('Unsupported OpenPLC project format: devices/pin-mapping.json uses legacy pin name')
      }
      return parsed(devicePinSchema, pin, prefix)
    })
  }
  return projectIO(board, native)
}

function projectCommunication(servers, remotes) {
  return [
    ...servers.map((server, index) => {
      const detail = { protocol: server.protocol, object_type: 'server' }
      if (server.opcuaServerConfig?.addressSpace) {
        detail.opcua_nodes = server.opcuaServerConfig.addressSpace.nodes.map(node => ({
          nodeId: node.nodeId, pouName: node.pouName, variablePath: node.variablePath,
        }))
      }
      const name = server.name || 'server-' + index
      return { kind: 'communication_object', name, qualified_name: 'server/' + name, detail }
    }),
    ...remotes.map((remote, index) => {
      const detail = { protocol: remote.protocol, object_type: 'remote_device' }
      if (remote.modbusTcpConfig) {
        detail.io_points = remote.modbusTcpConfig.ioGroups.flatMap(group => group.ioPoints.map(point => ({
          id: point.id, name: point.name, iecLocation: point.iecLocation, alias: point.alias ?? null,
        })))
      }
      const name = remote.name || 'remote-' + index
      return { kind: 'communication_object', name, qualified_name: 'remote/' + name, detail }
    }),
  ]
}

function inspectCommunication(schemas, source) {
  const read = (files, schema, label) => files.map(file => parsed(schema, file.content, label + ' ' + file.path))
  // Match current Editor persistence: split files are authoritative. Existing
  // embedded collections are accepted only in the absence of split files and
  // only when native schemas validate them; no migration is performed.
  const select = (files, embedded, schema, label) => files.length
    ? read(files, schema, label)
    : array(embedded ?? [], 'project.json data.' + label).map((value, index) => parsed(schema, value, label + ' ' + index))
  return projectCommunication(
    select(source.servers, source.embeddedServers, schemas.PLCServerSchema, 'servers'),
    select(source.remotes, source.embeddedRemotes, schemas.PLCRemoteDeviceSchema, 'remoteDevices'),
  )
}

function inspectConfiguration(upstream, request) {
  const schemas = upstream('./src/backend/shared/types/PLC/open-plc')
  const source = JSON.parse(request.source)
  switch (request.scope) {
    case 'execution': return inspectExecution(schemas, source)
    case 'globals': return inspectGlobals(schemas, source)
    case 'gvls': return inspectGvls(schemas, source)
    case 'io': return inspectIO(upstream, source.configuration, source.mapping)
    case 'communication': return inspectCommunication(schemas, source)
    default: throw new Error('Unsupported native configuration scope')
  }
}

module.exports = {
  inspectConfiguration, inspectExecution, inspectGlobals, inspectGvls, inspectIO, projectCommunication,
  readGlobalModels, readGvlModels,
}
