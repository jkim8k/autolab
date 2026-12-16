# AutoLab 0.1.0rc4.dev1 (source preview, not released)

- Two install units: `autolab` (basic edition, CPU experiments) and `autolab-p`
  (example Physical AI extension: robot-bound synthetic observation and per-run message rooms).
  The basic edition installs and runs without the extension; the robot MCP and rooms are then unavailable.
- Pinned compositions, a durable CPU fixture worker, sealed evidence, record audit,
  backup/restore with cross-store checks, run comparison and a loopback read-only web view.
- Local MCP endpoints over stdio with an optional caller-grant policy.
- A mock GPU lane (no GPU is used).

Not included: GPU providers, model calls, live robot control and remote authentication.
Licensed under AGPL-3.0-only (`LICENSE`). Copyright (C) 2026 jkim8k.
