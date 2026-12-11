/* Native archive and language metadata. All inputs are data, never executed. */
'use strict'

function parseArchive(upstream, text) {
  return upstream('./src/backend/shared/library/parse-stlib-archive').parseStlibArchive(text)
}

function archiveMetadata(archive) {
  const manifest = archive.manifest
  const pous = [
    ...manifest.functions.map(fn => ({ name: fn.name, type: 'function' })),
    ...manifest.functionBlocks.map(fb => ({ name: fb.name, type: 'function-block' })),
  ]
  const symbols = [
    ...pous.map(pou => pou.name),
    ...manifest.types.map(type => type.name),
    ...(manifest.globals || []).map(global => global.name),
    ...Object.keys(archive.globalConstants || {}),
  ]
  // Private inventory, not top-level POU or mutation namespace identities.
  const methods = manifest.functionBlocks.flatMap(fb =>
    (fb.methods || []).filter(m => m.visibility === 'PUBLIC' && !m.isAbstract)
      .map(m => ({ owner: fb.name, name: m.name })))
  return { name: manifest.name, version: manifest.version, pous, symbols, methods }
}

function libraryCatalog(upstream, archive) {
  // The native FB pin resolver returns the first matching block. Refuse an
  // ambiguous declaration rather than attaching that signature to another FB.
  const blockNames = archive.manifest.functionBlocks.map(fb => fb.name.toUpperCase())
  if (new Set(blockNames).size !== blockNames.length) {
    throw new Error('Ambiguous native library function-block declarations')
  }
  const library = upstream('./src/frontend/utils/stlib-to-system-library').stlibToSystemLibrary(archive)
  const resolvePins = upstream('./src/frontend/utils/PLC/function-block-pins').resolveFunctionBlockPins
  return library.pous.map(pou => {
    const pins = pou.type === 'function-block'
      ? resolvePins(pou.name, [], [archive.manifest])
      : pou.variables
    if (!pins) throw new Error('Native library pin resolution failed')
    return {
      name: pou.name, kind: pou.type, library: library.name,
      pins: pins.map(pin => ({ name: pin.name, class: pin.class, type: pin.type.value })),
    }
  })
}

function projectCallableSignatures(upstream, pous) {
  const resolvePins = upstream('./src/frontend/utils/PLC/function-block-pins').resolveFunctionBlockPins
  const interfaceClasses = new Set(['input', 'output', 'inOut'])
  return pous.filter(pou => pou.pouType === 'function' || pou.pouType === 'function-block').map(pou => {
    const variables = pou.pouType === 'function-block'
      ? resolvePins(pou.name, pous, [])
      : pou.interface.variables
    if (!variables) throw new Error('Native project function-block pin resolution failed')
    return {
      name: pou.name, kind: pou.pouType,
      return_type: pou.interface.returnType || null,
      pins: variables.filter(pin => interfaceClasses.has(pin.class))
        .map(pin => ({ name: pin.name, class: pin.class, type: pin.type.value })),
    }
  })
}

function libraryReferences(upstream, references) {
  const { PLCProjectLibraryRefSchema } = upstream('./src/backend/shared/types/PLC/open-plc')
  if (!Array.isArray(references)) throw new Error('project.json data.libraries must be an array')
  return references.map((entry, index) => {
    const label = 'library reference at index ' + index
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      throw new Error(label + ' is not an object')
    }
    if (typeof entry.name !== 'string' || !entry.name.trim()) throw new Error(label + ' is missing a name')
    // Old scoped reads permitted unspecified versions. An empty version remains
    // unspecified and never bypasses the unique-installed-archive requirement.
    const result = PLCProjectLibraryRefSchema.safeParse({
      ...entry, name: entry.name.trim(), version: entry.version ?? '',
    })
    if (!result.success) throw new Error(label + ' is invalid under the native OpenPLC schema')
    return { name: result.data.name, version: result.data.version || null }
  })
}

function selectOptInArchives(upstream, source) {
  const { selectBuildLibraryArchives } = upstream('./src/backend/shared/library/select-library-archives')
  // Reuse the native opt-in selection, not the whole build. Python has already
  // excluded ambiguous names in the operator-configured pool. Passing no
  // implicit bundled entries keeps this result scoped to explicit references.
  return selectBuildLibraryArchives([], source.archives.map(archive => ({
    name: archive.name, archive,
  })), source.names)
}

function namespaceCollision(upstream, source, name) {
  // The target POU itself is deliberately excluded. Physical source and data
  // type collisions, unreadable artifacts and exact revisions remain guarded
  // by Python; this projection supplements those checks, never authorizes a write.
  const { elementNameCollision } = upstream('./src/frontend/store/slices/shared/name-collision')
  return elementNameCollision({
    project: { data: {
      pous: [], dataTypes: [], globalVariableLists: source.gvls,
      configurations: { resource: { globalVariables: source.globals } },
    } },
    libraries: { system: source.libraries },
    unparsedDataTypeFiles: [],
  }, name, 'pou')
}

function languageVocabulary(upstream) {
  const types = upstream('./src/frontend/utils/plc-constants/types')
  const extensions = upstream('./src/frontend/utils/PLC/pou-file-extensions')
  const groups = [
    ['program', types.PLCProgramLanguages],
    ['function', types.PLCFunctionLanguages],
    ['function-block', types.PLCFunctionBlockLanguages],
  ]
  const languages = Object.create(null)
  for (const [kind, ids] of groups) {
    for (const raw of ids) {
      const id = raw.toLowerCase()
      if (!Object.hasOwn(languages, id)) {
        let fileExtensions
        try { fileExtensions = [extensions.getExtensionFromLanguage(id)] }
        catch (error) {
          if (id !== 'sfc') throw error
          fileExtensions = []
        }
        languages[id] = { extensions: fileExtensions, kinds: [] }
      }
      languages[id].kinds.push(kind)
    }
  }
  const placement = upstream('./src/frontend/utils/graphical/placement-elements')
  const ldNodes = upstream('./src/frontend/store/slices/ladder/types').zodLadderNodeTypesSchema.options
  const fbdNodes = upstream('./src/frontend/store/slices/fbd/types').zodFBDNodeTypesSchema.options
  // The pinned FBD enum calls the wire-jumper node 'connection'; the actual
  // placement vocabulary and builders use connector/continuation. Preserve
  // the existing public persisted-node vocabulary, not the stale enum spelling.
  const fbd = [...new Set([...fbdNodes.filter(kind => kind !== 'connection'),
    ...placement.getPlacementElements('fbd').map(item => item.id)])]
  const ldPlacement = placement.getPlacementElements('ld').map(item => {
    const node = placement.ladderPlacementNode(item.id)
    return { kind: node.type, variant: node.variant || 'default' }
  })
  return { languages, graphical: { ld: ldNodes, fbd }, ldPlacement }
}

module.exports = {
  parseArchive, archiveMetadata, libraryCatalog, projectCallableSignatures,
  libraryReferences, selectOptInArchives, namespaceCollision, languageVocabulary,
}
