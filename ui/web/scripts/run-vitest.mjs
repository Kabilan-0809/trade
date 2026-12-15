// Start Vitest from the canonical path. On Windows a working directory spelled
// "c:\..." instead of "C:\..." makes Vitest load itself twice and every suite
// fails with "Cannot read properties of undefined (reading 'config')".
import { realpathSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { join } from 'node:path'

const cwd = realpathSync.native(process.cwd())
process.chdir(cwd)
const bin = join(cwd, 'node_modules', 'vitest', 'vitest.mjs')
const r = spawnSync(process.execPath, [bin, 'run', ...process.argv.slice(2)], { cwd, stdio: 'inherit' })
process.exit(r.status ?? 1)
