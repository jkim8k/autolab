# Physical-agent framework

This package owns actor-scoped observation and per-run messaging. It does not import the experiment engine. Its dependency on the standard library is limited to local persistence and data handling.

| Interface | Contract |
|---|---|
| `eco_tools(room_database, run_id, robot, observer)` | Bind a tool catalog to a run and one robot. The observer accepts those two IDs and returns a JSON-compatible observation. This tool catalog has no experiment controls. |
| `human_tools(room_database, authorize_run)` | Bind the human participant with a callback that authorizes each run. It provides human message post and read only. |
| `Room.post(client_key, text, audience)` | Use the bound actor and run. Duplicate keys with equal content return the original record. A key with different text or recipient conflicts. |
| `Room.read(after)` | Return up to 100 visible messages in ascending order and the next cursor. The recipient, author or broadcast scope determines visibility. |

A host owns authorization before binding a robot, and supplies the observation provider. In the AutoLab first edition, `autolab.integration` checks the run and injects a synthetic observation. The framework holds no evaluator, worker, experiment database, model credentials, or motor backend.
