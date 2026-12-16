# AutoLab

AutoLab is a local platform for reproducible Physical AI experiments. It assembles a pinned experiment, runs a simulated worker on the CPU, seals the evidence, and shows the record in a read-only loopback web view.

> **Status: source preview.** Licensed under the GNU Affero General Public License v3 (`LICENSE`). Everything here runs on the CPU with synthetic data. There is no GPU, no model call, and no robot control.

## Two install units

| Unit | Package | What it adds |
|---|---|---|
| **AutoLab** (basic edition) | `autolab` | Pinned compositions, CPU worker, sealed evidence and audit, backup/restore, comparison, results web view, operator MCP, mock GPU lane |
| **AutoLab-P** (example extension) | `autolab-p` (`autolab_physical`) | Robot-bound synthetic observation and per-run message rooms, for the extension's example profile |

The basic edition runs on its own. Without AutoLab-P, the robot MCP server is unavailable and the operator MCP offers no room tools. Both packages use only the Python standard library and need Python 3.8 or later.

## Install the basic edition

Create a virtual environment and run the commands from the directory that holds the release wheels.

<!-- verify:basic-install -->
```sh
python -m pip install --no-index ./autolab-0.1.0rc4.dev1-py3-none-any.whl
```

## Run the example

<!-- verify:basic-run -->
```sh
autolab catalog
autolab demo --work-dir .autolab-demo
autolab demo --work-dir .autolab-demo
autolab history --study demo --work-dir .autolab-demo
autolab backup --work-dir .autolab-demo --out autolab-backup.tar
autolab verify-backup autolab-backup.tar
autolab restore autolab-backup.tar --work-dir restored-demo
autolab history --study demo --work-dir restored-demo
```

`demo` runs the basic profile `autolab/cpu-basic@1`. The run intentionally ends with a task timeout and no official judgement. Repeating the command returns the same run. `--slot 2` starts a new one. Each run records its composition digest, which equals the profile's digest in `autolab catalog`. `autolab audit RUN_ID --work-dir .autolab-demo` checks the sealed evidence against that composition. A backup is checked again before it is restored.

Open the run in the results view:

<!-- verify:view -->
```sh
autolab view --work-dir .autolab-demo --port 0
```

The view prints its loopback URL; `--port 0` picks a free port (the default is 8765). `/` lists the runs, `/record?run=RUN_ID` shows a run's audit, and `/manage` shows modules and connections, `/manage/inventory` the code, MCP tools and support scope, and `/manage/interfaces` the interface table with its code, tests and evidence. The JSON views are under `/replay/autolab/` (`runs`, `status`, `evidence`, `audit`, `compare`).

## Add AutoLab-P

<!-- verify:physical-install -->
```sh
python -m pip install --no-index --find-links . ./autolab_p-0.1.0rc4.dev1-py3-none-any.whl
```

Submit the extension's profile at its reviewed digest. Read a synthetic observation as one of the run's robots over the robot MCP, then post to the run's room:

<!-- verify:physical-run -->
```sh
autolab catalog | python -c 'import json,sys; r=[r for r in json.load(sys.stdin)["recipes"] if r["extension"]][0]; print(r["id"], r["composition_digest"])' > profile.txt
read -r profile digest < profile.txt
run=$(autolab submit --work-dir .autolab-demo --study physical --slot 1 --profile "$profile" --digest "$digest" | python -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
robot=$(autolab inventory --work-dir .autolab-demo | python -c 'import json,sys; print([s["robot"] for s in json.load(sys.stdin)["mcp"]["servers"] if "robot" in s][-1])')
autolab audit "$run" --work-dir .autolab-demo
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"skill_observe","arguments":{}}}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"room_post","arguments":{"client_key":"k1","text":"ready"}}}' \
  '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"room_read","arguments":{}}}' \
  | autolab robot-mcp --work-dir "$PWD/.autolab-demo" --run-id "$run" --robot "$robot"
autolab mcp-probe --work-dir "$PWD/.autolab-demo" --run-id "$run"
```

The observation is synthetic. A basic-edition run never reaches the robot MCP or the rooms, even when AutoLab-P is installed.

## Test

From a source checkout, with the units you want to test installed:

<!-- verify:tests -->
```sh
python -B -m unittest discover -s tests -p 'test_*.py'
```

Tests that need AutoLab-P skip when it is not installed. Set `AUTOLAB_REQUIRE_PHYSICAL=1` to make them fail instead of skipping. To build from source, run `python -m pip install .` for AutoLab and `python -m pip install ./extensions/autolab-p` for AutoLab-P. Both need setuptools 61 or later.

## More

- [Operator guide](autolab/README.md): CLI, MCP endpoints, caller grants, mock GPU lane, records
- [AutoLab-P contract](extensions/autolab-p/README.md): embedding the physical framework
- [Release notes](RELEASE-NOTES.md), [credits](CREDITS.md)

## License

Copyright (C) 2026 jkim8k

AutoLab and AutoLab-P are free software: you can redistribute them and/or modify them under the terms of the GNU Affero General Public License, version 3, as published by the Free Software Foundation. They are distributed in the hope that they will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE) for details.

The results view (`autolab view`) is a network service. If you run a modified version for users over a network, section 13 of the license asks you to offer them its source.
