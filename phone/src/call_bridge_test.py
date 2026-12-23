import asyncio
from types import SimpleNamespace

import pytest
from pyee.asyncio import AsyncIOEventEmitter

from call.call_client import CallClient, CallLeft
from call.remote_tracks import RemoteTracks
from call.sfu_link import SfuLink
from call_bridge import CallBridge
from staff_attribute import STAFF_ATTRIBUTE, staff_attributes


async def _nothing(*_: object) -> None:
    pass


async def _forever(*_: object) -> None:
    await asyncio.sleep(60)


async def _idle() -> bool:
    return True


class _Participant:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.written: list[str] = []
        self.attributes: dict[str, str] = {}
        self.failed = asyncio.Event()
        self.recorded = asyncio.Event()

    publish_track = staticmethod(_nothing)

    async def set_attributes(self, attributes: dict[str, str]) -> None:
        if self.failures:
            self.failures -= 1
            self.failed.set()
            raise ConnectionError("the room did not take the attributes")
        self.attributes.update(attributes)
        self.written.append(attributes[STAFF_ATTRIBUTE])
        self.recorded.set()

    async def perform_rpc(self, *, payload: str, **_: object) -> str:
        return payload


def _bridge(participant: _Participant) -> CallBridge:
    room = SimpleNamespace(local_participant=participant, remote_participants={})
    return CallBridge(room, "caller", "assistant")  # type: ignore[arg-type]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _watch_staff(bridge: CallBridge) -> asyncio.Task[None]:
    client = SimpleNamespace(report_state=_nothing, report_idle=_idle)
    bridge._ready.set()
    return asyncio.create_task(bridge._mark_staff(client))  # type: ignore[arg-type]


async def test_staff_presence_is_written_once_per_change():
    participant = _Participant()
    bridge = _bridge(participant)
    task = _watch_staff(bridge)
    try:
        bridge._on_members(["caller", "user-7"])
        bridge._on_members(["caller", "user-7"])
        await _settle()
        bridge._on_members(["caller", "user-7", "user-8"])
        bridge._on_members(["caller"])
        await _settle()
        assert participant.written == ["true", "false"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("present", [True, False])
async def test_a_failed_staff_write_retries_on_a_stable_roster(present: bool):
    participant = _Participant(failures=1)
    participant.attributes = staff_attributes(not present)
    bridge = _bridge(participant)
    task = _watch_staff(bridge)
    try:
        bridge._on_members(["caller", "user-7"] if present else ["caller"])
        await asyncio.wait_for(participant.failed.wait(), 1)
        assert participant.written == []
        assert bridge._to_call.muted and bridge._from_call.muted
        await asyncio.wait_for(participant.recorded.wait(), 2)
        await _settle()
        assert participant.written == [staff_attributes(present)[STAFF_ATTRIBUTE]]
        assert not bridge._to_call.muted and not bridge._from_call.muted
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _mock_playout(monkeypatch: pytest.MonkeyPatch, play=_forever) -> None:
    import call_bridge

    monkeypatch.setattr(call_bridge, "play_mix", play)
    monkeypatch.setattr(call_bridge, "room_source", lambda: None)
    monkeypatch.setattr(call_bridge, "MixTrack", lambda mix: None)
    monkeypatch.setattr(call_bridge.rtc.LocalAudioTrack, "create_audio_track", lambda *_: None)


async def test_a_failed_playout_ends_the_bridge_during_the_call(monkeypatch: pytest.MonkeyPatch):
    async def failing_playout(*_: object) -> None:
        raise ConnectionError("the room took no more audio")

    _mock_playout(monkeypatch, failing_playout)
    client = SimpleNamespace(run=_forever, publish=_forever, wait_for_media_loss=_forever)
    with pytest.raises(ConnectionError, match="no more audio"):
        await asyncio.wait_for(_bridge(_Participant()).bridge(client), 5)  # type: ignore[arg-type]


@pytest.mark.parametrize("terminal", ["failed", "closed"])
async def test_a_terminal_peer_state_ends_the_bridge_with_signaling_open(
    monkeypatch: pytest.MonkeyPatch, terminal: str
):
    class Peer(AsyncIOEventEmitter):
        connectionState = "connected"

    peer = Peer()
    monkeypatch.setattr("call.sfu_link.peer_connection", lambda *_args, **_kwargs: peer)
    _mock_playout(monkeypatch)
    client = CallClient("ws://example.test", {}, lambda *_: None, lambda _: None, lambda _: None)
    client._link = SfuLink([], _nothing, RemoteTracks(lambda *_: None, lambda _: None))
    monkeypatch.setattr(client, "run", _forever)
    monkeypatch.setattr(client, "publish", _forever)
    running = asyncio.create_task(_bridge(_Participant()).bridge(client))
    await _settle()
    peer.connectionState = terminal
    peer.emit("connectionstatechange")
    with pytest.raises(CallLeft, match="media connection lost"):
        await asyncio.wait_for(running, 2)


@pytest.mark.parametrize("transition", ["arrival", "departure"])
async def test_a_stalled_handoff_ends_the_bridge_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch, transition: str
):
    _mock_playout(monkeypatch)
    monkeypatch.setattr("call_bridge.STAFF_HANDOFF_TIMEOUT", 0.1)
    monkeypatch.setattr("call_bridge.STAFF_RETRY", 0.01)
    participant = _Participant(failures=100 if transition == "arrival" else 0)
    bridge = _bridge(participant)
    client = SimpleNamespace(
        run=_forever, publish=_nothing, wait_for_media_loss=_forever, report_state=_nothing
    )
    bridge._on_members(["caller", "user-7"])
    running = asyncio.create_task(bridge.bridge(client))  # type: ignore[arg-type]
    if transition == "departure":
        await asyncio.wait_for(participant.recorded.wait(), 1)
        await _settle()
        participant.failures = 100
        bridge._on_members(["caller"])
    with pytest.raises(CallLeft, match=f"staff {transition} could not be confirmed"):
        await asyncio.wait_for(running, 2)
    assert bridge._to_call.muted and bridge._from_call.muted
