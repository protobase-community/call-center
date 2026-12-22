import { execFile } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

// Applies the project's migrations and the framework's steps protobase.snapshot.json records to the database at `url`,
// with `protobase migrate`, as `bun run db:migrate` and the platform do.

const root = fileURLToPath(new URL('..', import.meta.url))
const cli = fileURLToPath(new URL('../node_modules/.bin/protobase', import.meta.url))

export const migrate = async (url: string) => {
  await promisify(execFile)(cli, ['migrate', url], { cwd: root })
}
