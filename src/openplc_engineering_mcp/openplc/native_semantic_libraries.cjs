/* Native selected library context for read-only analysis, never code generation. */
'use strict'

const fs = require('node:fs')
const path = require('node:path')
const { createHash } = require('node:crypto')
const { parseArchive } = require('./native_catalog.cjs')

const upper = name => name.toUpperCase()
const identifier = value => typeof value === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(value)
const hash = raw => createHash('sha256').update(raw).digest('hex')

// The pinned desktop Editor includes STruC++'s bundled archives and the
// vendor HMI widget archives, in directory/file order. Read only those fixed
// installation directories, never a path from project metadata or a request.
function bundledSources(upstream) {
  const root = path.dirname(upstream.resolve('./package.json'))
  const directories = [
    path.join(path.dirname(upstream.resolve('strucpp/package.json')), 'libs'),
    path.join(root, 'vendor', 'hmi-widgets'),
  ]
  const sources = []
  let remaining = 32 * 1024 * 1024
  for (const [index, directory] of directories.entries()) {
    if (!fs.existsSync(directory) && index === 1) continue
    for (const filename of fs.readdirSync(directory).sort()) {
      if (!filename.endsWith('.stlib')) continue
      const file = path.join(directory, filename)
      const stat = fs.lstatSync(file)
      if (!stat.isFile() || stat.size > remaining) throw new Error('Unsupported bundled library inventory')
      const raw = fs.readFileSync(file)
      remaining -= raw.length
      if (remaining < 0) throw new Error('Bundled semantic archives exceed the size limit')
      sources.push({ key: index + '/' + filename, raw, revision: hash(raw) })
    }
  }
  if (!sources.length) throw new Error('Pinned bundled semantic archive inventory unavailable')
  return sources
}

function prepareLibraries(upstream, refs, supplied, includeBundled = false) {
  const unsupported = reason => ({ unsupported: reason })
  if (!refs.length && !includeBundled) {
    return supplied?.length ? unsupported('Unexpected semantic library archive') : null
  }
  if (!Array.isArray(supplied) || supplied.length !== refs.length) {
    return unsupported('Explicit semantic library archives are unavailable')
  }
  const sources = bundledSources(upstream)
  const bundled = sources.map(item => parseArchive(upstream, item.raw.toString('utf8')))
  const installed = supplied.map((item, index) => {
    const ref = refs[index]
    if (!item || typeof item.source !== 'string' || item.name !== ref.name ||
        (ref.version !== null && item.version !== ref.version)) {
      throw new Error('Invalid supplied semantic archive identity')
    }
    const archive = parseArchive(upstream, item.source)
    if (archive.manifest.name !== item.name || archive.manifest.version !== item.version) {
      throw new Error('Native archive identity mismatch')
    }
    return { name: item.name, archive }
  })
  // A named explicit archive that overlaps a preinstalled name is not
  // qualified here: the actual desktop registry determines that case.
  const bundledNames = new Set(bundled.map(a => upper(a.manifest.name)))
  if (bundledNames.size !== bundled.length ||
      installed.some(a => bundledNames.has(upper(a.name)))) {
    return unsupported('Ambiguous bundled and explicitly enabled library identity')
  }
  const { selectBuildLibraryArchives } =
    upstream('./src/backend/shared/library/select-library-archives')
  const active = selectBuildLibraryArchives(bundled, installed, refs.map(r => r.name))
  if (active.missing.length || active.archives.length !== bundled.length + installed.length) {
    return unsupported('Native active library selection is incomplete')
  }
  const explicit = new Set(installed.map(entry => entry.archive))
  const names = new Map()
  const symbols = new Map()
  const builtinBlocks = new Map()
  const add = (name, entry) => {
    const key = upper(name)
    names.set(key, (names.get(key) || 0) + 1)
    if (entry) symbols.set(key, entry)
  }
  for (const archive of active.archives) {
    const manifest = archive.manifest
    for (const [kind, entries] of [
      ['library_function', manifest.functions],
      ['library_fb_instance', manifest.functionBlocks],
    ]) {
      for (const entry of entries) {
        const identity = { kind, name: entry.name, library: manifest.name, version: manifest.version }
        add(entry.name, explicit.has(archive) ? identity : null)
        if (!explicit.has(archive) && manifest.isBuiltin && kind === 'library_fb_instance' &&
            !entry.implementation) builtinBlocks.set(upper(entry.name), identity)
      }
    }
    for (const entry of [...manifest.types, ...(manifest.globals || []), ...(manifest.interfaces || [])]) {
      add(entry.name, null)
    }
    for (const name of Object.keys(archive.globalConstants || {})) add(name, null)
  }
  const unique = new Map([...symbols].filter(([key]) => names.get(key) === 1))
  const verify = () => {
    const current = bundledSources(upstream)
    if (current.length !== sources.length || current.some((item, i) =>
      item.key !== sources[i].key || item.revision !== sources[i].revision)) {
      throw new Error('Bundled semantic archive inventory changed during inspection')
    }
  }
  return { archives: active.archives, unique,
    builtinBlocks: new Map([...builtinBlocks].filter(([key]) => names.get(key) === 1)),
    reserved: new Set(names.keys()), verify }
}

// Project declarations may replace native library registrations. Remove all
// such names before resolving an archive's synthetic native declaration.
function qualifyLibrarySymbols(context, ast, symbolTables) {
  if (!context) return new Map()
  const occupied = new Set([
    ...ast.programs, ...ast.functions, ...ast.functionBlocks, ...ast.types, ...ast.interfaces,
  ].map(item => upper(item.name)))
  for (const block of ast.globalVarBlocks) {
    for (const decl of block.declarations) for (const name of decl.names) occupied.add(upper(name))
  }
  for (const config of ast.configurations) {
    for (const block of config.varBlocks) {
      for (const decl of block.declarations) for (const name of decl.names) occupied.add(upper(name))
    }
  }
  const qualified = new Map()
  for (const [key, identity] of context.unique) {
    if (occupied.has(key) || !identifier(identity.name) || identity.library.includes('::')) continue
    const symbol = identity.kind === 'library_function'
      ? symbolTables.lookupFunction(identity.name) : symbolTables.lookupFunctionBlock(identity.name)
    if (!symbol || upper(symbol.name) !== key) continue
    if (identity.kind === 'library_fb_instance' && symbol.libraryName !== identity.library) continue
    if (identity.kind === 'library_function' && ast.functions.includes(symbol.declaration)) continue
    // Native function symbols do not carry libraryName in the pinned SDK.
    // Unique registered manifest identity plus an absent project declaration
    // is required; the actual semantic symbol is retained for call proof.
    qualified.set(key, { identity, symbol })
  }
  return qualified
}

// Require the entire native inheritance chain to be uniquely identified in
// the selected archive set. No guessed base or virtual/interface dispatch.
function qualifiedLibraryLineage(upstream, symbols, ast, symbolTables) {
  const { fbLineage, functionBlockLookup } = upstream('strucpp/dist/semantic/fb-lineage.js')
  const lookup = functionBlockLookup(ast, symbolTables)
  return name => {
    const chain = fbLineage(name, lookup)
    if (!chain.length || chain.length > 32 || chain.at(-1).extends) return null
    if (chain.some(block => {
      const qualified = symbols.get(upper(block.name))
      return qualified?.identity.kind !== 'library_fb_instance' ||
        qualified.symbol.declaration !== block || block.implements?.length
    })) return null
    return chain
  }
}

// Older archives without exported member inventories cannot prove lookup.
// Retain the native declaration itself, and do not fall through an
// inaccessible, abstract or ambiguous nearest method.
function qualifyLibraryMethods(symbols, lineage) {
  const methods = new Map()
  for (const [key, { identity, symbol }] of symbols) {
    if (identity.kind !== 'library_fb_instance' || !symbol.membersExported) continue
    for (const method of symbol.declaration.methods) {
      const name = upper(method.name)
      if (!identifier(method.name) || method.visibility !== 'PUBLIC' || method.isAbstract ||
          symbol.declaration.methods.filter(m => upper(m.name) === name).length !== 1) continue
      methods.set(key + '.' + name, {
        method, identity: { kind: 'library_method',
          name: identity.name + '.' + method.name, library: identity.library, version: identity.version },
      })
    }
  }
  const resolve = (typeName, methodName) => {
    const chain = lineage(typeName)
    if (!chain || chain[0].isAbstract ||
        chain.some(block => !symbols.get(upper(block.name)).symbol.membersExported)) return null
    for (const block of chain) {
      const matches = block.methods.filter(m => upper(m.name) === upper(methodName))
      if (!matches.length) continue
      const qualified = methods.get(upper(block.name) + '.' + upper(methodName))
      return matches.length === 1 && qualified?.method === matches[0]
        ? { ...qualified, chain } : null
    }
    return null
  }
  return { methods, resolve }
}

module.exports = { prepareLibraries, qualifyLibrarySymbols, qualifiedLibraryLineage, qualifyLibraryMethods }
