/* Qualify static, non-reference access paths using pinned compiler helpers. */
'use strict'

// Native scope and a resolved leaf type alone do not prove that every
// intermediate name refers to a persisted declaration. Limit native member
// lookups to verified project types/FBs and validate rank and index shape.
// No interpretation of pointer, instance-path, alias or runtime identity.
function createAccessResolver(upstream, ast, typeNames, projectBlock, local, reserved) {
  const {
    resolveAccessType, resolveFieldDeclaration, resolveArrayElementAccessType,
    resolveArrayShape, evalIntConst, isTypeInCategory,
  } = upstream('strucpp/dist/semantic/type-utils.js')
  const plain = type => type && !type.isReference && type.referenceKind === 'none' &&
    !type.referenceChain?.length && !type.elementReferenceChain?.length && !type.inlineDefinition
  const projectType = name => {
    if (reserved.has(name.toUpperCase())) return undefined
    return typeNames.get(name.toUpperCase())?.declaration
  }
  const fieldIdentity = (name, field) => {
    const type = projectType(name)
    const block = !type && projectBlock(name)
    if (type?.definition.kind !== 'StructDefinition' && !block) return undefined
    const declaration = resolveFieldDeclaration(name, field, ast)
    if (!declaration || !plain(declaration.type)) return undefined
    if (block && !block.varBlocks.some(b => ['VAR_INPUT', 'VAR_OUTPUT', 'VAR_IN_OUT'].includes(b.blockType) &&
        b.declarations.includes(declaration))) return undefined
    const member = declaration.names.find(n => n.toUpperCase() === field.toUpperCase())
    if (!member) return undefined
    return { owner: type || block, declaration, member }
  }
  const lookup = {
    field: (name, field) => fieldIdentity(name, field)?.declaration,
    arrayElement: name => {
      const type = projectType(name)
      if (type?.definition.kind !== 'ArrayDefinition' || !plain(type.definition.elementType)) return undefined
      return resolveArrayElementAccessType(name, ast)
    },
  }
  const indexType = index => {
    if (index.resolvedType) return isTypeInCategory(index.resolvedType, 'ANY_INT')
    // Array FB call receivers are not necessarily annotated by the native
    // checker. A bare integer index still has a native scoped declaration.
    if (index.kind === 'VariableExpression' && !index.instancePath && !index.typedLiteral &&
        !index.isDereference && !index.subscripts.length && !index.fieldAccess.length &&
        !index.accessChain?.length) {
      const symbol = local(index.name)
      return plain(symbol?.declaration.type) && symbol.type &&
        isTypeInCategory(symbol.type, 'ANY_INT')
    }
    if (index.kind === 'UnaryExpression' && index.operator === '-') return indexType(index.operand)
    return index.kind === 'LiteralExpression' && index.literalType === 'INT'
  }
  const resolve = (node, symbol) => {
    if (!node || node.kind !== 'VariableExpression' || node.instancePath || node.typedLiteral ||
        node.isDereference || !plain(symbol?.declaration.type)) return null
    const steps = node.accessChain ?? []
    if (!steps.length || steps.length > 16) return null
    let current = symbol.declaration.type
    const indices = []
    let member
    for (const step of steps) {
      // Only a terminal field names the accessed member itself; an
      // intermediate member is a traversal, not a whole-member write.
      member = undefined
      if (step.kind === 'subscript') {
        if (!current.arrayDimensions && projectType(current.name)?.definition.kind !== 'ArrayDefinition') return null
        const shape = resolveArrayShape(current, ast)
        if (!shape || shape.dims.length !== step.indices.length ||
            shape.dims.some(d => !d || !Number.isSafeInteger(d.start) ||
              !Number.isSafeInteger(d.end) || d.end < d.start)) return null
        for (let i = 0; i < step.indices.length; i++) {
          const index = step.indices[i]
          const constant = evalIntConst(index)
          if (constant !== undefined) {
            if (!Number.isSafeInteger(constant) || constant < shape.dims[i].start ||
                constant > shape.dims[i].end || !indexType(index)) return null
          } else if (!indexType(index)) return null
          indices.push(index)
        }
      } else if (step.kind === 'field') {
        member = fieldIdentity(current.name, step.name)
        if (!member) return null
      } else return null
      current = resolveAccessType(current, { ...node, accessChain: [step] }, lookup)
      if (!plain(current)) return null
    }
    return { type: current, indices, steps, member }
  }
  return { resolve, indexType }
}

module.exports = { createAccessResolver }
