import asyncio
import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace

import pytest
from livekit import rtc

from staff_presence import StaffPresence


class _Agent:
    def __init__(self) -> None:
        self.events: list[object] = []

    def presence(
        self, interrupt: Callable[[], asyncio.Future[None] | None] | None = None
    ) -> StaffPresence:
        return StaffPresence(
            lambda present: self.events.append(("queue staff", present)),
            lambda on: self.events.append(("listening", on)),
            interrupt or (lambda: self.events.append("interrupted")),
            lambda message: self.events.append(json.loads(message)),
        )


def test_staff_joining_stops_the_music_and_silences_the_assistant():
    agent = _Agent()
    presence = agent.presence()
    presence.update(True)
    assert presence.present
    assert agent.events == [("queue staff", True), ("listening", False), "interrupted"]


def test_the_last_staff_member_leaving_hands_the_caller_back():
    agent = _Agent()
    presence = agent.presence()
    presence.update(True)
    agent.events.clear()
    presence.update(False)
    assert not presence.present
    assert agent.events == [("queue staff", False), ("listening", True), {"staff": "left"}]


def test_an_unchanged_presence_does_nothing():
    agent = _Agent()
    presence = agent.presence()
    presence.update(False)
    presence.update(True)
    presence.update(True)
    assert agent.events.count("interrupted") == 1
    assert {"staff": "left"} not in agent.events


class _Room:
    def __init__(self, participants: list[object]) -> None:
        self.remote_participants = {str(i): p for i, p in enumerate(participants)}
        self.handlers: dict[str, object] = {}
        self.rpc: dict[str, Callable[[rtc.RpcInvocationData], Awaitable[str]]] = {}
        self.local_participant = SimpleNamespace(
            register_rpc_method=self.rpc.__setitem__, unregister_rpc_method=self.rpc.pop
        )

    def on(self, event: str, handler: object) -> None:
        self.handlers[event] = handler

    def off(self, event: str, handler: object) -> None:
        self.handlers.pop(event, None)


async def test_acknowledgement_waits_for_the_interrupted_playout():
    from staff_attribute import STAFF_ACK
    from staff_presence import watch_staff

    interrupted: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    bridge = SimpleNamespace(
        kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT, identity="0", attributes={}
    )
    room = _Room([bridge])
    presence = _Agent().presence(lambda: interrupted)
    stop = watch_staff(room, presence)  # type: ignore[arg-type]
    try:
        acknowledge = room.rpc[STAFF_ACK]
        request = rtc.RpcInvocationData("arrival", "0", "true", 2)
        # A timed-out acknowledgement cannot cancel the underlying interruption.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(acknowledge(request), 0.02)
        assert presence.present
        assert not interrupted.done()
        interrupted.set_result(None)
        assert await acknowledge(request) == "true"
    finally:
        stop()


async def test_bridge_can_mute_before_a_write_succeeds_but_cannot_resume_before_a_leave():
    from staff_attribute import STAFF_ACK, staff_attributes
    from staff_presence import watch_staff

    bridge = SimpleNamespace(
        kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT, identity="0", attributes={}
    )
    room = _Room([bridge])
    presence = _Agent().presence()
    stop = watch_staff(room, presence)  # type: ignore[arg-type]
    acknowledge = room.rpc[STAFF_ACK]
    arrive = rtc.RpcInvocationData("arrival", "0", "true", 2)
    depart = rtc.RpcInvocationData("departure", "0", "false", 2)
    assert await acknowledge(arrive) == "true"
    assert presence.present
    assert await acknowledge(depart) == ""
    assert presence.present
    bridge.attributes = staff_attributes(False)
    late_attributes = room.handlers.get("participant_attributes_changed")
    if callable(late_attributes):
        late_attributes(bridge.attributes, bridge)
    assert presence.present
    assert await acknowledge(depart) == "false"
    assert not presence.present
    stop()


def test_a_tool_that_finishes_while_staff_are_in_gets_no_reply():
    from types import SimpleNamespace

    from staff_presence import quiet_tool_replies

    presence = _Agent().presence()
    on_executed = quiet_tool_replies(presence)
    cancelled: list[bool] = []
    event = SimpleNamespace(cancel_tool_reply=lambda: cancelled.append(True))
    on_executed(event)  # type: ignore[arg-type]
    assert cancelled == []
    presence.update(True)
    on_executed(event)  # type: ignore[arg-type]
    assert cancelled == [True]
