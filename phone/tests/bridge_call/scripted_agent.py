"""Answer the bridge test's SIP calls with prerecorded audio and scripted handoff."""

import asyncio
import os

from livekit import rtc
from livekit.agents import AgentServer, BackgroundAudioPlayer, JobContext, cli

from agent_name import AGENT_NAME
from bridge_dispatch import dispatch_bridge
from call_center import CallCenter
from call_center_settings import call_center_settings
from hold_queue import HoldQueue
from staff_presence import StaffPresence, watch_staff

server = AgentServer(host="127.0.0.1")


@server.rtc_session(agent_name=AGENT_NAME)
async def entrypoint(ctx: JobContext) -> None:
    center = CallCenter(call_center_settings(os.environ))
    await ctx.connect()
    caller = await ctx.wait_for_participant(kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP)
    number = caller.attributes.get("sip.phoneNumber")
    call_id = await center.register_call(ctx.room.name, number)
    player = BackgroundAudioPlayer()
    await player.start(room=ctx.room)
    queue = HoldQueue(player, "hold_music/hold-music.ogg", 5, lambda _: None, lambda _: None)
    greeting = None

    def speak(_: str) -> None:
        nonlocal greeting
        greeting = player.play("/bridge-test/clips/confirm.wav", loop=True)

    def interrupt() -> None:
        if greeting is not None:
            greeting.stop()

    presence = StaffPresence(queue.staff_in, lambda _: None, interrupt, speak)
    stop_watching = watch_staff(ctx.room, presence)

    disconnected = asyncio.Event()

    @ctx.room.on("participant_disconnected")
    def on_disconnected(participant: rtc.RemoteParticipant) -> None:
        if participant.identity == caller.identity:
            disconnected.set()

    async def finish() -> None:
        stop_watching()
        queue.end_wait()
        await player.aclose()
        await center.end_call(call_id)

    ctx.add_shutdown_callback(finish)
    await dispatch_bridge(ctx.api, ctx.room.name, call_id, ctx.room.local_participant.identity)
    if number == os.environ["BRIDGE_TEST_HOLD_CALLER"]:
        # SIPp plays the request for a person at 8 seconds.
        await asyncio.sleep(11)
        if disconnected.is_set():
            ctx.shutdown()
            return
        queue.start()
        await center.wait_in_queue(call_id)
    elif not presence.present:
        speak("")
    await disconnected.wait()
    ctx.shutdown()


if __name__ == "__main__":
    cli.run_app(server)
