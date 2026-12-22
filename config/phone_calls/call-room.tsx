/** @jsxImportSource @protobase/layout */
import { Call, Show, Text } from '@protobase/layout'
import { callerMember, phoneCallParam } from './call-address'

/**
 * The call on a phone call's record page while it goes on: Join, and the call itself once the page joins it at the
 * record's standard `?call=join` address. functions/phone-call.ts admits staff by their user id and the line as the caller.
 */
export const callRoom = (
  <Show when="status != 'ended'">
    <Show when="bridge_connection:*" fallback={<Text>The caller is not connected yet.</Text>}>
      <Call function="phone-call" query={{ [phoneCallParam]: '{{id}}' }} names={{ [callerMember]: 'Caller' }} others="Staff member" />
    </Show>
  </Show>
)
