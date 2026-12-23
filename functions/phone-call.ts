import { badRequest, defineFunction, forbidden, type FunctionRecords } from '@protobase/server'
import { callerMember, phoneCallParam, phoneRoomParam } from '../config/phone_calls/call-address'
import { phoneCallHandoff } from './_shared/phone-call-handoff'

// Admits a member to the call on a phone call's record: staff as themselves, the phone line's account as the caller.
// The phone line reports when it has media and when it hands the caller to staff.

const staffRoles = ['agent', 'manager']

const refuseEnded = async (records: FunctionRecords, key: string) => {
  const { record } = await records.get('phone_calls', key)
  if (record.status === 'ended') throw forbidden('call-ended', `Phone call ${key} has ended`)
  return record
}

export default defineFunction({ roles: [...staffRoles, 'phone_line'] }, async (request, { session, records, db, calls, acceptWebSocket }) => {
  const { searchParams } = new URL(request.url)
  const key = searchParams.get(phoneCallParam)
  if (!key) throw badRequest('missing-phone-call', `The ${phoneCallParam} parameter names the phone call to join`)
  const staff = session.user.roles.some((role) => staffRoles.includes(role))
  const record = { resource: 'phone_calls', key }
  const recheck = async () => {
    const call = await refuseEnded(records, key)
    if (!staff && searchParams.get(phoneRoomParam) !== call.room_name) {
      throw forbidden('caller-room-mismatch', 'The SIP room does not match this phone call')
    }
    if (staff && (!call.bridge_connection || !(await calls.of(record)).some(
      (item) => item.ended_at === null && item.members.some((member) => member.member === callerMember),
    ))) {
      throw forbidden('caller-not-connected', 'The caller is not connected yet')
    }
  }
  await recheck()
  const events = await calls.join({
    record,
    member: staff ? String(session.user.id) : callerMember,
    publish: ['microphone'],
    recheck,
  })
  return acceptWebSocket(staff ? events : phoneCallHandoff(db, Number(key), events, () => calls.of(record)))
})
