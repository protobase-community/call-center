import { sql, type Kysely } from 'kysely'
import type { SocketEvents } from '@protobase/server'
import { callerMember } from '../../config/phone_calls/call-address'

type CallRoster = { ended_at: string | null; members: { member: string }[] }

/** The phone line reports media readiness and staff handoff over its own call socket. */
export const phoneCallHandoff = (
  db: Kysely<any>, id: number, events: SocketEvents, readCalls: () => Promise<CallRoster[]>,
): SocketEvents => {
  const connection = crypto.randomUUID()
  const call = () => db.updateTable('public.phone_calls').where('id', '=', id)
  const ownCall = () => call().where('bridge_connection', '=', connection)
  const hasStaff = async () => (await readCalls()).some((item) =>
    item.ended_at === null && item.members.some(({ member }) => member !== callerMember)
  )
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
          if (!ready || !(await hasStaff())) return
          await ownCall()
            .set({ status: 'active', answered_at: sql`coalesce(answered_at, now())` })
            .where('status', 'in', ['incoming', 'waiting'])
            .execute()
          return
        case 'phone-line:idle': {
          const idle = ready && !(await hasStaff())
          if (idle) {
            await ownCall().set({ status: 'incoming', waiting_since: null }).where('status', '=', 'active').execute()
          }
          await socket.send(JSON.stringify({ type: 'phone-line:idle', idle }))
          return
        }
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
