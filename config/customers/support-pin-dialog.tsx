/** @jsxImportSource @protobase/layout */
import { Dialog, Input, dialog } from '@protobase/layout'

/** Asks for a customer's new support PIN; functions/set-support-pin.ts refuses one that is not six digits. */
export const supportPinDialog = dialog(
  'support_pin',
  <Dialog title="Set support PIN">
    <Input
      name="pin"
      label="Support PIN"
      help="Six digits, which the customer keys or says when they call"
      required
      patterns={[{ match: '^.{0,6}$', text: 'At most 6 characters' }]}
    />
  </Dialog>,
)
