/* Development evidence: read raw snapshot text through the pinned parser and store. */
'use strict'

const fs = require('node:fs')
const { loadUpstream } = require('../src/openplc_engineering_mcp/openplc/native_bridge.cjs')
const upstream = loadUpstream(process.argv[2])
const raw = JSON.parse(fs.readFileSync(0, 'utf8'))
const parsed = upstream('./src/backend/shared/utils/parse-project-files')
  .parseRawProjectFiles({ ...raw, projectPath: '/native-model' })
if (parsed.fatalErrors?.length || parsed.warnings?.length) {
  throw new Error(JSON.stringify({ fatal: parsed.fatalErrors, warnings: parsed.warnings }))
}
const store = upstream('./src/frontend/store').createOpenPLCStore()
store.getState().projectActions.setProject({ meta: parsed.meta, data: parsed.projectData })
const { meta, data } = store.getState().project
process.stdout.write(JSON.stringify({
  name: meta.name,
  pous: data.pous.map(pou => ({ name: pou.name, language: pou.body.language })),
  tasks: data.configurations.resource.tasks,
  instances: data.configurations.resource.instances,
}))
