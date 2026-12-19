import { readdir } from 'node:fs/promises'
import type { FunctionSource } from '@protobase/server'

// The project's functions, as `protobase build` finds them in functions/: `functions/<name>.ts` or
// `functions/<name>/index.ts`, leaving out shared code (`_`), dotfiles and tests.

const functionsDirectory = new URL('../functions/', import.meta.url)

export const projectFunctions = async () => {
  const found = (await readdir(functionsDirectory, { withFileTypes: true }))
    .filter((entry) => !/^[_.]/.test(entry.name) && (entry.isDirectory() || (entry.name.endsWith('.ts') && !/\.(test|spec|d)\.ts$/.test(entry.name))))
    .map((entry) => (entry.isDirectory() ? [entry.name, `${entry.name}/index.ts`] : [entry.name.slice(0, -'.ts'.length), entry.name]))
  const entries = await Promise.all(
    found.map(async ([name, file]) => [name, (await import(new URL(file!, functionsDirectory).href)).default as FunctionSource]),
  )
  return Object.fromEntries(entries) as Record<string, FunctionSource>
}
