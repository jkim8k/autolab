"""Thin AutoLab-P adapter for vectorized Isaac Lab rollouts: calls policy.compute_isaaclab_action()."""
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from autolab_p.sim import IsaacSimAdapter, SimSession
from policy import compute_isaaclab_action

if __name__ == "__main__":
    with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:
        import gymnasium as gym
        import isaaclab_tasks  # noqa: F401 - registers Isaac Lab vectorized tasks

        task = str(sim.params.get("task", "Isaac-Reach-v0"))
        num_envs = int(sim.params.get("num_envs", 16))
        env = gym.make(task, num_envs=num_envs)
        try:
            def policy(obs):
                return compute_isaaclab_action(obs, env.action_space, sim.params)

            def extract_state(gym_env, obs, info):
                if isinstance(info, dict) and "position" in info:
                    return info
                return {}

            IsaacSimAdapter.run_gym_rollout(sim, env, policy, state_extractor=extract_state)
        finally:
            env.close()
