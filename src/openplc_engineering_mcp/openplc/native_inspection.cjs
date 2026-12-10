/* Shared domain projections over upstream engineering models. No source grammar. */
'use strict'

function inspectPouHeader(upstream, header, documentation, kind) {
  const parser = upstream('./src/frontend/utils/PLC/pou-text-parser')
  const match = parser.matchPouHeader(header, kind)
  if (!match || header.slice(match.text.length).trim()) {
    throw new Error('Invalid native POU header')
  }
  // The byte-preserving adapter isolates the leading comment. The native
  // documentation parser requires a newline after it, even for an isolated
  // comment segment. This separator is never written to the source file.
  const extracted = documentation
    ? parser.extractDocumentation(documentation + '\n')
    : { documentation: '', remainingContent: '' }
  if (extracted.remainingContent.trim()) throw new Error('Invalid native POU documentation')
  return {
    name: match.name,
    return_type: match.returnType ?? null,
    documentation: extracted.documentation || null,
  }
}

function projectVariable(v) {
  return {
    name: v.name,
    class: v.class,
    type: v.type.value,
    location: v.location || null,
    initial_value: v.initialValue ?? null,
    documentation: v.documentation || null,
  }
}

function projectDatatype(dt) {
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

module.exports = { inspectPouHeader, projectVariable, projectDatatype }
