import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type { FunctionSocket } from '@protobase/server'
import { phoneCallSocketPath } from '../config/phone_calls/call-address'
import { phoneCallHandoff } from '../functions/_shared/phone-call-handoff'
import { startApp } from './app'

// Joining the call on a phone call's record through functions/phone-call.ts, on a database of its own. The test app
// serves no WebSockets, so a caller the function admits gets 426 once it has, and one it refuses its problem.

let app: Awaited<ReturnType<typeof startApp>>

beforeAll(async () => {
  app = await startApp()
}, 60_000)

afterAll(async () => {
  await app?.close()
})

const admitted = 426

const insertCall = async (room_name: string, status: string) => {
  const [call] = await app.sql`
    insert into public.phone_calls (room_name, caller_number, status) values (${room_name}, '+31 20 555 0101', ${status})
    returning id`
  return call!.id as number
}

const readCall = async (id: number) => {
  const [call] = await app.sql`select status, answered_at from public.phone_calls where id = ${id}`
  return call!
}

describe('joining a phone call', () => {
  it('admits the phone line, and refuses anyone outside the call roles', async () => {
    const id = await insertCall('call-roles', 'incoming')
    expect((await app.open('phone_line', phoneCallSocketPath(id, 'call-roles'))).status).toBe(admitted)
    for (const role of ['admin', 'customer']) {
      const response = await app.open(role, phoneCallSocketPath(id))
      expect(response.status).toBe(403)
      expect(await response.json()).toMatchObject({ type: expect.stringContaining('function-forbidden') })
    }
  })

  it('refuses the phone line when its SIP room does not match the record', async () => {
    const id = await insertCall('call-room-match', 'incoming')
    for (const room of [undefined, 'call-somewhere-else']) {
      const response = await app.open('phone_line', phoneCallSocketPath(id, room))
      expect(response.status).toBe(403)
      expect(await response.json()).toMatchObject({ type: expect.stringContaining('caller-room-mismatch') })
    }
  })

  it('is refused once the call has ended', async () => {
    const id = await insertCall('call-ended', 'ended')
    for (const role of ['agent', 'phone_line']) {
      const response = await app.open(role, phoneCallSocketPath(id))
      expect(response.status).toBe(403)
      expect(await response.json()).toMatchObject({ type: expect.stringContaining('call-ended') })
    }
  })

  it('keeps waiting calls in the queue while the caller has no media connection', async () => {
    const id = await insertCall('call-answered', 'waiting')
    expect((await app.open('phone_line', phoneCallSocketPath(id, 'call-answered'))).status).toBe(admitted)
    for (const role of ['agent', 'manager']) {
      const response = await app.open(role, phoneCallSocketPath(id))
      expect(response.status).toBe(403)
      expect(await response.json()).toMatchObject({ type: expect.stringContaining('caller-not-connected') })
    }
    expect(await readCall(id)).toMatchObject({ status: 'waiting', answered_at: null })
  })

  it('records handoff only after the bridge is ready and returns the caller after staff leave', async () => {
    const id = await insertCall('call-handoff', 'waiting')
    const sent: unknown[] = []
    const socket: FunctionSocket = { send: async (message) => { sent.push(message) }, bufferedAmount: 0, close: () => {} }
    const members = [{ member: 'caller' }]
    const bridge = phoneCallHandoff(app.db, id, {}, async () => [{ ended_at: null, members }])
    await bridge.onMessage?.('phone-line:staff', socket)
    expect(await readCall(id)).toMatchObject({ status: 'waiting', answered_at: null })
    await bridge.onMessage?.('phone-line:ready', socket)
    await bridge.onMessage?.('phone-line:staff', socket)
    expect(await readCall(id)).toMatchObject({ status: 'waiting', answered_at: null })
    members.push({ member: 'agent-1' })
    await bridge.onMessage?.('phone-line:staff', socket)
    const answered = await readCall(id)
    expect(answered).toMatchObject({ status: 'active', answered_at: expect.any(Date) })
    await bridge.onMessage?.('phone-line:idle', socket)
    expect(await readCall(id)).toEqual(answered)
    expect(sent).toEqual(['{"type":"phone-line:idle","idle":false}'])
    members.pop()
    await bridge.onMessage?.('phone-line:idle', socket)
    expect(await readCall(id)).toEqual({ ...answered, status: 'incoming' })
    expect(sent.at(-1)).toEqual('{"type":"phone-line:idle","idle":true}')
    members.push({ member: 'agent-1' })
    await bridge.onMessage?.('phone-line:staff', socket)
    expect(await readCall(id)).toEqual(answered)
    await bridge.onClose?.(1000, '')
    expect(await readCall(id)).toEqual({ ...answered, status: 'incoming' })
  })
})
