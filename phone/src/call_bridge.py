"""One phone call's bridge: the caller's SIP room and the Protobase call on its record, joined.

Into the Protobase call goes one microphone track: every audio track of the SIP room mixed, the
caller, the assistant and the hold music. Into the SIP room goes one track of the bridge's own:
every member of the Protobase call mixed. Neither side hears itself, since the bridge never
receives its own track in either. The bridge marks in its room attributes whether staff are in
the call, which the agent follows, and leaves the call when the caller hangs up.
"""

import asyncio
import logging
from collections.abc import Callable

from aiortc import MediaStreamTrack
from livekit import rtc

from audio_mix import AudioMix
from call.call_client import CallClient
from call_audio import feed_member
from keyed_tasks import KeyedTasks
from mix_track import MixTrack
from room_audio import feed_room_track, play_mix, room_source
from staff_attribute import STAFF_ACK, STAFF_ATTRIBUTE, staff_attributes, staff_in, staff_present

TRACK_NAME = "protobase-call"
MEDIA_TIMEOUT = 15.0
STAFF_WRITE_TIMEOUT = 2.0
STAFF_RETRY = 0.25
logger = logging.getLogger(__name__)

OpenCall = Callable[[str], CallClient]


class CallBridge:
    def __init__(self, room: rtc.Room, caller_identity: str, assistant_identity: str) -> None:
        self._room = room
        self._caller_identity = caller_identity
        self._assistant_identity = assistant_identity
        self._to_call = AudioMix()
        self._from_call = AudioMix()
        self._to_call.muted = self._from_call.muted = True
        self._room_tracks = KeyedTasks()
        self._members = KeyedTasks()
        self._background = KeyedTasks()
        self._marking: asyncio.Task[None] | None = None
        self._wanted: bool | None = None
        self._confirmed_staff = False
        self._ready = asyncio.Event()
        self._staff_changed = asyncio.Event()
        self.hung_up = asyncio.Event()

    def open_call(self, url: str) -> OpenCall:
        """A client for the call at `url` that joins with a session cookie."""
        return lambda cookie: CallClient(
            url, {"Cookie": cookie}, self._on_member_audio, self._members.stop, self._on_members
        )

    def hear_room(self) -> None:
        """Feeds every audio track of the room, but the bridge's own, into the call's mix."""
        self._room.on("track_subscribed", self._on_subscribed)
        self._room.on("track_unsubscribed", self._on_unsubscribed)
        self._room.on("participant_disconnected", self._on_disconnected)
        for participant in self._room.remote_participants.values():
            for publication in participant.track_publications.values():
                if publication.track is not None:
                    self._on_subscribed(publication.track, publication, participant)
        if self._caller_identity not in self._room.remote_participants:
            self.hung_up.set()

    async def bridge(self, client: CallClient) -> None:
        """Both directions, until the caller hangs up or the call ends for the bridge."""
        source = room_source()
        track = rtc.LocalAudioTrack.create_audio_track(TRACK_NAME, source)
        options = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        await self._room.local_participant.publish_track(track, options)
        # plays until cancelled: when it ends, it failed, and the caller would hear no staff
        playout = self._background.start("playout", play_mix(self._from_call, source))
        # the call's messages, the answer to the publish too, come in while it runs
        call = asyncio.create_task(client.run())
        publishing = asyncio.create_task(self._publish(client))
        hung_up = asyncio.create_task(self.hung_up.wait())
        handoff = asyncio.create_task(self._report_staff(client))
        first = asyncio.FIRST_COMPLETED
        try:
            await asyncio.wait([call, publishing, hung_up, playout, handoff], return_when=first)
            if publishing.done() and not playout.done():
                # raises when the call refused the bridge's audio
                await publishing
                await asyncio.wait([call, hung_up, playout, handoff], return_when=first)
            if handoff.done():
                await handoff
        finally:
            for task in (publishing, hung_up, call, handoff):
                task.cancel()
            await asyncio.wait([publishing, hung_up, call, handoff])
        if playout.done():
            # ends the bridge with the playout's failure; the caller stays with the assistant
            await playout
        if call.done() and not call.cancelled():
            # the call ended for the bridge: CallLeft says why
            await call

    async def _publish(self, client: CallClient) -> None:
        async with asyncio.timeout(MEDIA_TIMEOUT):
            await client.publish(MixTrack(self._to_call))
        await client.report_state("ready")
        self._ready.set()

    async def _report_staff(self, client: CallClient) -> None:
        await self._ready.wait()
        reported = False
        while True:
            active = self._confirmed_staff
            if active != reported:
                await client.report_state("staff" if active else "idle")
                reported = active
            await self._staff_changed.wait()
            self._staff_changed.clear()

    async def close(self, client: CallClient | None) -> None:
        self._room.off("track_subscribed", self._on_subscribed)
        self._room.off("track_unsubscribed", self._on_unsubscribed)
        self._room.off("participant_disconnected", self._on_disconnected)
        try:
            if client is not None:
                await client.leave()
        finally:
            # each group closes even when one before it raises
            try:
                await self._room_tracks.close()
            finally:
                try:
                    await self._members.close()
                finally:
                    await self._background.close()

    def _on_subscribed(
        self,
        track: rtc.Track,
        publication: rtc.RemoteTrackPublication,
        participant: rtc.RemoteParticipant,
    ) -> None:
        if track.kind != rtc.TrackKind.KIND_AUDIO or publication.sid in self._room_tracks:
            return
        work = feed_room_track(track, self._to_call, publication.sid)
        self._room_tracks.start(publication.sid, work)

    def _on_unsubscribed(
        self,
        track: rtc.Track,
        publication: rtc.RemoteTrackPublication,
        participant: rtc.RemoteParticipant,
    ) -> None:
        self._room_tracks.stop(publication.sid)

    def _on_disconnected(self, participant: rtc.RemoteParticipant) -> None:
        if participant.identity == self._caller_identity:
            self.hung_up.set()

    def _on_member_audio(self, member: str, sid: str, track: MediaStreamTrack) -> None:
        self._members.start(sid, feed_member(track, self._from_call, sid))

    def _on_members(self, members: list[str]) -> None:
        """Stop the media handoff while the room's staff signal is out of date."""
        present = staff_in(members)
        if present == self._wanted:
            return
        self._wanted = present
        self._to_call.muted = self._from_call.muted = True
        if self._marking is None or self._marking.done():
            self._background.stop("staff")
            self._marking = self._background.start("staff", self._mark_staff())

    async def _mark_staff(self) -> None:
        participant = self._room.local_participant
        reported_failure = False
        while (present := self._wanted) is not None:
            attributes = staff_attributes(present)
            value = attributes[STAFF_ATTRIBUTE]
            try:
                if staff_present(participant.attributes) != present:
                    async with asyncio.timeout(STAFF_WRITE_TIMEOUT):
                        await participant.set_attributes(attributes)
            except Exception:
                if not reported_failure:
                    logger.warning("Could not write staff presence, will retry", exc_info=True)
                    reported_failure = True
            recorded = staff_present(participant.attributes) == present
            try:
                if self._wanted == present and (present or recorded):
                    async with asyncio.timeout(STAFF_WRITE_TIMEOUT):
                        acknowledged = await participant.perform_rpc(
                            destination_identity=self._assistant_identity,
                            method=STAFF_ACK,
                            payload=value,
                        )
                    if recorded and acknowledged == value and self._wanted == present:
                        self._confirmed_staff = present
                        self._to_call.muted = self._from_call.muted = False
                        self._staff_changed.set()
                        return
            except Exception:
                if not reported_failure:
                    logger.warning("Could not confirm staff presence, will retry", exc_info=True)
                    reported_failure = True
            await asyncio.sleep(STAFF_RETRY)
