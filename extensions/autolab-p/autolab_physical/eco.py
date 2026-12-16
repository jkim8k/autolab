"""Run- and actor-bound tools with an injected observation provider."""

from .rhub import PARTICIPANTS, Room


def eco_tools(room_database, run_id, robot, observer):
    if robot not in PARTICIPANTS - {"human"}:
        raise ValueError("unknown robot")
    room = Room(room_database, run_id, robot)

    def observe():
        return {"run_id": run_id, "robot": robot, "observation": observer(run_id, robot)}

    return {
        "skill_observe": (observe, {}, ()),
        "room_post": (room.post, {"client_key": "string", "text": "string", "audience": "string"}, ("client_key", "text")),
        "room_read": (room.read, {"after": "integer"}, ()),
    }


def human_tools(room_database, authorize_run):
    def room_post(run_id, client_key, text, audience=None):
        authorize_run(run_id)
        return Room(room_database, run_id, "human").post(client_key, text, audience)

    def room_read(run_id, after=0):
        authorize_run(run_id)
        return Room(room_database, run_id, "human").read(after)

    return {
        "room_post": (room_post, {"run_id": "string", "client_key": "string", "text": "string", "audience": "string"},
                      ("run_id", "client_key", "text")),
        "room_read": (room_read, {"run_id": "string", "after": "integer"}, ("run_id",)),
    }
