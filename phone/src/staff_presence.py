"""The agent stepping back while staff are in the Protobase call, and taking over when they leave.

The bridge marks in its participant's attributes whether staff are in the call (see
staff_attribute.py). When the first arrives, the hold music stops and no wait starts, the
assistant stops hearing the caller, breaks off what it was saying, and makes no reply of a tool
result that comes in later. When the last leaves, or the bridge does, while the
caller is still there, the assistant hears the caller again and learns so as {"staff": "left"}.
"""

from collections.abc import Callable

from livekit import rtc
from livekit.agents import FunctionToolsExecutedEvent

from staff_attribute import STAFF_ACK, STAFF_ATTRIBUTE, staff_present
from tool_result import tool_result


class StaffPresence:
    def __init__(
        self,
        queue_staff: Callable[[bool], None],
        listen: Callable[[bool], None],
        interrupt: Callable[[], object],
        report: Callable[[str], object],
    ) -> None:
        # tells the hold queue, which ends a wait and starts none while staff are in
        self._queue_staff = queue_staff
        self._listen = listen
        self._interrupt = interrupt
        self._report = report
        self.present = False

    def update(self, present: bool) -> None:
        if present == self.present:
            return
        self.present = present
        self._queue_staff(present)
        if present:
            self._listen(False)
            self._interrupt()
            return
        self._listen(True)
        self._report(tool_result(staff="left"))


def quiet_tool_replies(presence: StaffPresence) -> Callable[[FunctionToolsExecutedEvent], None]:
    """A `function_tools_executed` handler: a tool that finishes while staff are in, such as a
    lookup that outlived the interruption, gets no spoken reply."""

    def on_executed(event: FunctionToolsExecutedEvent) -> None:
        if presence.present:
            event.cancel_tool_reply()

    return on_executed


def watch_staff(room: rtc.Room, presence: StaffPresence) -> Callable[[], None]:
    """Follows the bridge's attributes in the room; returns a function that stops."""
    speaking_with_staff: set[str] = set()

    def update(identity: str, present: bool) -> None:
        if present:
            speaking_with_staff.add(identity)
        else:
            speaking_with_staff.discard(identity)
        presence.update(bool(speaking_with_staff))

    def on_attributes(changed: dict[str, str], participant: rtc.Participant) -> None:
        if (
            participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT
            and (present := staff_present(changed)) is not None
        ):
            update(participant.identity, present)

    def on_disconnected(participant: rtc.RemoteParticipant) -> None:
        update(participant.identity, False)

    def acknowledge(request: rtc.RpcInvocationData) -> str:
        bridge = room.remote_participants.get(request.caller_identity)
        if bridge is None or bridge.kind != rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            return ""
        # A failed attribute write must not prevent a trusted room agent from asking us to mute.
        if request.payload == "true":
            update(bridge.identity, True)
            return "true"
        # Resuming requires the leave to be visible to the assistant too.
        if request.payload == "false" and bridge.attributes.get(STAFF_ATTRIBUTE) == "false":
            update(bridge.identity, False)
            return "false"
        return ""

    room.local_participant.register_rpc_method(STAFF_ACK, acknowledge)
    room.on("participant_attributes_changed", on_attributes)
    room.on("participant_disconnected", on_disconnected)
    # staff may have joined before the watch began, such as while the session started
    for participant in room.remote_participants.values():
        on_attributes(participant.attributes, participant)

    def stop() -> None:
        room.local_participant.unregister_rpc_method(STAFF_ACK)
        room.off("participant_attributes_changed", on_attributes)
        room.off("participant_disconnected", on_disconnected)

    return stop
