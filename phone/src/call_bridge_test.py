import asyncio
from types import SimpleNamespace

import pytest

from call_bridge import CallBridge
from staff_attribute import STAFF_ATTRIBUTE


class _Participant:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.written: list[str] = []
        self.attributes: dict[str, str] = {}
        self.failed = asyncio.Event()

    async def set_attributes(self, attributes: dict[str, str]) -> None:
        if self.failures:
            self.failures -= 1
            self.failed.set()
            raise ConnectionError("the room did not take the attributes")
        self.attributes.update(attributes)
        self.written.append(attributes[STAFF_ATTRIBUTE])

    async def perform_rpc(self, *, payload: str, **_: str) -> str:
        return payload


def _bridge(participant: _Participant) -> CallBridge:
    room = SimpleNamespace(local_participant=participant, remote_participants={})
    return CallBridge(room, "caller", "assistant")  # type: ignore[arg-type]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_staff_presence_is_written_once_per_change():
    participant = _Participant()
    bridge = _bridge(participant)
    bridge._on_members(["caller", "user-7"])
    bridge._on_members(["caller", "user-7"])
    await _settle()
    bridge._on_members(["caller", "user-7", "user-8"])
    bridge._on_members(["caller"])
    await _settle()
    assert participant.written == ["true", "false"]


@pytest.mark.parametrize("present", [True, False])
async def test_a_failed_staff_write_retries_on_a_stable_roster(present: bool):
    from staff_attribute import staff_attributes

    participant = _Participant(failures=1)
    participant.attributes = staff_attributes(not present)
    bridge = _bridge(participant)
    bridge._on_members(["caller", "user-7"] if present else ["caller"])
    await asyncio.wait_for(participant.failed.wait(), 1)
    assert participant.written == []
    assert bridge._to_call.muted and bridge._from_call.muted
    await asyncio.wait_for(bridge._staff_changed.wait(), 2)
    assert participant.written == [staff_attributes(present)[STAFF_ATTRIBUTE]]
    assert not bridge._to_call.muted and not bridge._from_call.muted
    await bridge._background.close()


async def test_a_failed_playout_ends_the_bridge_during_the_call(monkeypatch: pytest.MonkeyPatch):
    import call_bridge

    async def failing_playout(*_: object) -> None:
        raise ConnectionError("the room took no more audio")

    async def forever(*_: object) -> None:
        await asyncio.sleep(60)

    async def published(*_: object) -> None:
        return

    monkeypatch.setattr(call_bridge, "play_mix", failing_playout)
    monkeypatch.setattr(call_bridge, "room_source", lambda: None)
    monkeypatch.setattr(call_bridge, "MixTrack", lambda mix: None)
    monkeypatch.setattr(call_bridge.rtc.LocalAudioTrack, "create_audio_track", lambda *_: None)
    participant = SimpleNamespace(publish_track=published)
    room = SimpleNamespace(local_participant=participant, remote_participants={})
    client = SimpleNamespace(run=forever, publish=forever)
    bridge = CallBridge(room, "caller", "assistant")  # type: ignore[arg-type]
    with pytest.raises(ConnectionError, match="no more audio"):
        await asyncio.wait_for(bridge.bridge(client), 5)  # type: ignore[arg-type]
