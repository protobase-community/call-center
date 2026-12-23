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
from call.call_client import CallClient, CallLeft
from call_audio import feed_member
from keyed_tasks import KeyedTasks
from mix_track import MixTrack
from room_audio import feed_room_track, play_mix, room_source
from staff_attribute import STAFF_ACK, STAFF_ATTRIBUTE, staff_attributes, staff_in, staff_present

TRACK_NAME = "protobase-call"
MEDIA_TIMEOUT = 15.0
STAFF_WRITE_TIMEOUT = 2.0
STAFF_HANDOFF_TIMEOUT = 6.0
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
        self._wanted: bool | None = None
        self._confirmed_staff = False
        self._staff_deadline: float | None = None
        self._ready = asyncio.Event()
        self._roster_changed = asyncio.Event()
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
        handoff = asyncio.create_task(self._mark_staff(client))
        media = asyncio.create_task(client.wait_for_media_loss())
        ending = [call, hung_up, playout, handoff, media]
        tasks = [*ending, publishing]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if done == {publishing}:
                await publishing
                done, _ = await asyncio.wait(ending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                await task
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _publish(self, client: CallClient) -> None:
        async with asyncio.timeout(MEDIA_TIMEOUT):
            await client.publish(MixTrack(self._to_call))
        await client.report_state("ready")
        self._ready.set()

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
        self._staff_deadline = (
            asyncio.get_running_loop().time() + STAFF_HANDOFF_TIMEOUT
            if present or self._wanted
            else None
        )
        self._wanted = present
        self._to_call.muted = self._from_call.muted = True
        self._roster_changed.set()

    async def _mark_staff(self, client: CallClient) -> None:
        await self._ready.wait()
        while True:
            await self._roster_changed.wait()
            self._roster_changed.clear()
            present = self._wanted is True
            try:
                async with asyncio.timeout_at(self._staff_deadline):
                    if not await self._sync_staff(client, present):
                        await asyncio.sleep(STAFF_RETRY)
                        self._roster_changed.set()
            except TimeoutError as error:
                transition = "arrival" if present else "departure"
                raise CallLeft(f"staff {transition} could not be confirmed") from error

    async def _sync_staff(self, client: CallClient, present: bool) -> bool:
        participant = self._room.local_participant
        attributes = staff_attributes(present)
        try:
            if staff_present(participant.attributes) != present:
                async with asyncio.timeout(STAFF_WRITE_TIMEOUT):
                    await participant.set_attributes(attributes)
        except Exception:
            logger.debug("Could not write staff presence, will retry", exc_info=True)
        recorded = staff_present(participant.attributes) == present
        if self._wanted != present or (not present and not recorded):
            return False
        if not present and self._confirmed_staff:
            # A new request to wait must see Incoming once the assistant starts listening.
            if not await client.report_idle():
                return False
            self._confirmed_staff = False
            if self._wanted != present:
                return False
        value = attributes[STAFF_ATTRIBUTE]
        try:
            async with asyncio.timeout(STAFF_WRITE_TIMEOUT):
                acknowledged = await participant.perform_rpc(
                    destination_identity=self._assistant_identity,
                    method=STAFF_ACK,
                    payload=value,
                    response_timeout=STAFF_WRITE_TIMEOUT,
                )
        except Exception:
            logger.debug("Could not confirm staff presence, will retry", exc_info=True)
            return False
        if not recorded or acknowledged != value or self._wanted != present:
            return False
        if present and not self._confirmed_staff:
            await client.report_state("staff")
            self._confirmed_staff = True
        if self._wanted == present:
            self._to_call.muted = self._from_call.muted = False
        return self._wanted == present
