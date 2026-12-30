// The part of Protobase the app's scripts and tests use whose types @protobase/types leaves out. They run with the package
// itself, from the `protobase` command or the dev image.
declare module '@protobase/server/config-exports' {
  import type { PageDefinition } from '@protobase/layout'
  import type { createAdmin } from '@protobase/server'

  type AdminInput = Parameters<typeof createAdmin>[0]
  type Listed = 'resources' | 'views' | 'dialogs' | 'bottomBars' | 'subscriptions'

  export const configExports: (config: Record<string, unknown>) => Required<Pick<AdminInput, Listed>> &
    Pick<AdminInput, 'userMenu'> & { pages: PageDefinition[] }
}
