"""Thin AutoLab-P executor adapter: validates PhysX UDS gate & AstraHarness, then submits astra_harness.py ONLY.

All 2D/PhysX rollouts, safety envelope enforcement, and trajectory grading execute inside the
immutable benchmark/score.py evaluator so executor tampering or trajectory forgery is impossible.
"""
import json
import os
import shutil
import socket
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from astra_harness import AstraHarness  # noqa: E402
from autolab_p.env import ENV_PARAM_KEY, decode_env_param  # noqa: E402


def _check_physx_uds(env_rec):
    backend = str(((env_rec or {}).get("spec") or {}).get("params", {}).get("physics_backend") or "cpu_fallback").strip().lower()
    if backend != "physx":
        return
    sock_path = os.environ.get("AUTOLAB_ISAAC_UDS") or os.environ.get("AUTOLAB_BRIDGE_ISAAC_UDS")
    if not sock_path or not os.path.exists(sock_path):
        raise RuntimeError(
            "real_backend_required: physics_backend='physx' requires a live Isaac Sim UDS bridge "
            "set via AUTOLAB_ISAAC_UDS (no silent 2D fallback is permitted)."
        )
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5.0)
        sock.connect(sock_path)
    except OSError as err:
        raise RuntimeError(
            f"real_backend_required: failed connecting to AUTOLAB_ISAAC_UDS={sock_path}: {err}"
        ) from err
    finally:
        sock.close()


if __name__ == "__main__":
    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    params = dict(cfg.get("params") or {})
    env_rec = decode_env_param(params.get(ENV_PARAM_KEY)) if params.get(ENV_PARAM_KEY) else None
    _check_physx_uds(env_rec)
    # Sanity-check AstraHarness instantiation (MITNC-1.0 Claude block + backend config) before sealing
    AstraHarness({k: v for k, v in params.items() if k != ENV_PARAM_KEY})
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_HERE / "astra_harness.py", out / "astra_harness.py")
    (out / "harness_config.json").write_text(
        json.dumps({"params": params, "seed": int(cfg.get("seed", 1))}, indent=1, sort_keys=True),
        encoding="utf-8",
    )
