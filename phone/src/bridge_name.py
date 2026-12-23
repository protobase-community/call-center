"""The name the bridge registers under, and the job the agent dispatches it with.

The agent dispatches it explicitly to a call's SIP room once the app registered the call, with
the call's id in the dispatch's metadata, so the bridge never joins a room on its own.
"""

import json

BRIDGE_NAME = "call-center-bridge"


def bridge_metadata(call_id: int, assistant: str) -> str:
    return json.dumps({"call_id": call_id, "assistant": assistant})


def bridged_call(metadata: str) -> tuple[int, str]:
    data = json.loads(metadata)
    call_id = data.get("call_id")
    if not isinstance(call_id, int):
        raise ValueError("The bridge's dispatch names no call id")
    assistant = data.get("assistant")
    if not isinstance(assistant, str) or not assistant:
        raise ValueError("The bridge's dispatch names no assistant")
    return call_id, assistant
