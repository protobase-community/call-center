/** @jsxImportSource @protobase/layout */
import { Dialog, Input, dialog } from '@protobase/layout'

/**
 * Asks for the customer number and support PIN a caller says. An answer that is too long is refused before it is sent,
 * so it uses up none of the call's tries.
 */
export const verifyCallerDialog = dialog(
  'verify_caller',
  <Dialog title="Verify caller">
    <Input name="customer_number" label="Customer number" required patterns={[{ match: '^.{0,20}$', text: 'At most 20 characters' }]} />
    <Input
      name="pin"
      label="Support PIN"
      help="The six digits the caller says"
      required
      patterns={[{ match: '^.{0,6}$', text: 'At most 6 characters' }]}
    />
  </Dialog>,
)
