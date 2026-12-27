"""Thin AutoLab-P adapter for mujoco-ppo@1: connects policy.py to SimSession + MuJoCoAdapter."""
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from autolab_p.sim import MuJoCoAdapter, SimSession
from policy import make_policy, reset_fn, reward_fn, success_fn

if __name__ == "__main__":
    with SimSession.from_env() as sim:
        tol = float(sim.env_params.get("goal_tolerance", 0.04))
        mj = MuJoCoAdapter.from_xml(sim.resolve_asset("scene"), sim=sim)
        policy = make_policy(sim.params)
        mj.run_rollout(
            sim,
            policy,
            reset_fn=reset_fn,
            reward_fn=reward_fn,
            success_fn=lambda state, ep: success_fn(state, ep, tol=tol),
            ee_site="ee",
            substeps=10,
        )
