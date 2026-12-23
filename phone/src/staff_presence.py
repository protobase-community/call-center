"""The agent stepping back while staff are in the Protobase call, and taking over when they leave.

The bridge asks the assistant directly when staff arrive or leave and records the change in
its room attributes (see staff_attribute.py). On arrival, the hold music stops, the assistant
stops listening and its speech is interrupted. Pending tools get no spoken reply. When the
last staff member or the bridge leaves, the assistant hears the caller again and learns so
as {"staff": "left"}.
"""

import asyncio
from collections.abc import Callable

from livekit import rtc
from livekit.agents import FunctionToolsExecutedEvent

from staff_attribute import STAFF_ACK, STAFF_ATTRIBUTE
from tool_result import tool_result


class StaffPresence:
    def __init__(
        self,
        queue_staff: Callable[[bool], None],
        listen: Callable[[bool], None],
        interrupt: Callable[[], asyncio.Future[None] | None],
        report: Callable[[str], object],
    ) -> None:
        # tells the hold queue, which ends a wait and starts none while staff are in
        self._queue_staff = queue_staff
        self._listen = listen
        self._interrupt = interrupt
        self._report = report
        self._interrupted: asyncio.Future[None] | None = None
        self.present = False

    def update(self, present: bool) -> None:
        if present == self.present:
            return
        self.present = present
        self._queue_staff(present)
        if present:
            self._listen(False)
            self._interrupted = self._interrupt()
            return
        self._interrupted = None
        self._listen(True)
        self._report(tool_result(staff="left"))

    async def wait_for_silence(self) -> bool:
        interrupted = self._interrupted
        if interrupted is not None:
            await asyncio.shield(interrupted)
        return self.present and self._interrupted is interrupted


def quiet_tool_replies(presence: StaffPresence) -> Callable[[FunctionToolsExecutedEvent], None]:
    """A `function_tools_executed` handler: a tool that finishes while staff are in, such as a
    lookup that outlived the interruption, gets no spoken reply."""

    def on_executed(event: FunctionToolsExecutedEvent) -> None:
        if presence.present:
            event.cancel_tool_reply()

    return on_executed


def watch_staff(room: rtc.Room, presence: StaffPresence) -> Callable[[], None]:
    """Follows the bridge's handoff requests; returns a function that stops."""
    speaking_with_staff: set[str] = set()

    def update(identity: str, present: bool) -> None:
        if present:
            speaking_with_staff.add(identity)
        else:
            speaking_with_staff.discard(identity)
        presence.update(bool(speaking_with_staff))

    def on_disconnected(participant: rtc.RemoteParticipant) -> None:
        update(participant.identity, False)

    async def acknowledge(request: rtc.RpcInvocationData) -> str:
        bridge = room.remote_participants.get(request.caller_identity)
        if bridge is None or bridge.kind != rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            return ""
        # A failed attribute write must not prevent a trusted room agent from asking us to mute.
        if request.payload == "true":
            update(bridge.identity, True)
            if await presence.wait_for_silence() and bridge.identity in speaking_with_staff:
                return "true"
            return ""
        # Resuming requires the leave to be visible to the assistant too.
        if request.payload == "false" and bridge.attributes.get(STAFF_ATTRIBUTE) == "false":
            update(bridge.identity, False)
            return "false"
        return ""

    room.local_participant.register_rpc_method(STAFF_ACK, acknowledge)
    # Attribute writes can arrive after their caller timed out. An attribute event alone
    # cannot release a handoff that the assistant already acknowledged.
    room.on("participant_disconnected", on_disconnected)

    def stop() -> None:
        room.local_participant.unregister_rpc_method(STAFF_ACK)
        room.off("participant_disconnected", on_disconnected)

    return stop
