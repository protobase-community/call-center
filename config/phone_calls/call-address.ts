// The address of the socket that admits a member to the call on a phone call's record (functions/phone-call.ts).

/** The query parameter that names the phone call. */
export const phoneCallParam = 'phone_call'
export const phoneRoomParam = 'room_name'

/** The socket's path for one phone call. */
export const phoneCallSocketPath = (key: string | number, room?: string) =>
  `/api/functions/phone-call?${new URLSearchParams({
    [phoneCallParam]: String(key),
    ...(room === undefined ? {} : { [phoneRoomParam]: room }),
  })}`

/** The member the phone line's account joins as; staff join as their user id. */
export const callerMember = 'caller'
