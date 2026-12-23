"""Putting the caller in the queue for a person, with hold music in their room.

The model says it is finding someone in the same reply that calls the tool, and the tool asks for
no reply: the music starts once that sentence has played, and the assistant stays silent until the
wait ends.
"""

from livekit.agents import RunContext, ToolError, ToolResult, function_tool, llm

from call_center import CallCenter, CallCenterError
from call_center_tools import leave_queue
from caller_info import CallerInfo
from hold_queue import HoldQueue
from tool_result import tool_result

_DESCRIPTION = """Put the caller in the queue for a person when they ask for one; they need no
verification first. Tell them in one
short sentence that you are finding someone, in the same reply, then call this tool. They hear
hold music until a person joins; you hear nothing meanwhile."""


def ask_for_person_tool(call_center: CallCenter, queue: HoldQueue) -> llm.FunctionTool:
    async def ask_for_person(context: RunContext[CallerInfo]) -> ToolResult:
        call_id = context.userdata.call_id
        if call_id is None:
            raise RuntimeError("The queue needs the call's record in the app")
        if queue.waiting:
            raise ToolError("The caller is waiting already")
        joins_before = queue.staff_joins
        # set first: a request that fails may still have set the call waiting, and leaving the
        # queue is safe for a call that never waited
        context.userdata.queued = True
        try:
            await call_center.wait_in_queue(call_id)
        except CallCenterError as error:
            if error.problem == "call-answered":
                context.userdata.queued = False
                raise ToolError("A person has answered this call already") from error
            raise
        await context.wait_for_playout()
        if queue.staff_present:
            context.userdata.queued = False
            return ToolResult(tool_result(changed={"call": "answered"}), reply_required=False)
        if queue.staff_joins != joins_before:
            # Staff had the caller and handed them back while the tool was still running.
            await leave_queue(call_center, context.userdata, call_id)
            return ToolResult(tool_result(changed={"call": "incoming"}), reply_required=False)
        queue.start()
        return ToolResult(tool_result(changed={"call": "waiting"}), reply_required=False)

    return function_tool(ask_for_person, description=_DESCRIPTION, on_duplicate="reject")
