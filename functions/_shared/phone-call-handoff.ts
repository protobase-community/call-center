import { sql, type Kysely } from 'kysely'
import type { SocketEvents } from '@protobase/server'

/** The phone line reports media readiness and staff handoff over its own call socket. */
export const phoneCallHandoff = (db: Kysely<any>, id: number, events: SocketEvents): SocketEvents => {
  const connection = crypto.randomUUID()
  const call = () => db.updateTable('public.phone_calls').where('id', '=', id)
  const ownCall = () => call().where('bridge_connection', '=', connection)
  let ready = false
  return {
    ...events,
    async onMessage(data, socket) {
      switch (data) {
        case 'phone-line:ready':
          if (ready) return
          await call().set({ bridge_connection: connection }).where('status', '!=', 'ended').execute()
          ready = true
          return
        case 'phone-line:staff':
          await ownCall()
            .set({ status: 'active', answered_at: sql`coalesce(answered_at, now())` })
            .where('status', 'in', ['incoming', 'waiting'])
            .execute()
          return
        case 'phone-line:idle':
          await ownCall().set({ status: 'incoming', waiting_since: null }).where('status', '=', 'active').execute()
          return
        default:
          await events.onMessage?.(data, socket)
      }
    },
    async onClose(code, reason) {
      try {
        await events.onClose?.(code, reason)
      } finally {
        if (ready) {
          await ownCall().set({
            bridge_connection: null,
            status: sql`case when status = 'active' then 'incoming' else status end`,
            waiting_since: sql`case when status = 'active' then null else waiting_since end`,
          }).execute()
        }
      }
    },
  }
}
