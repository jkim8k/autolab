"""Vectorized Isaac Lab executor using AutoLab-P SimSession + IsaacSimAdapter.run_gym_rollout."""
from autolab_p.sim import IsaacSimAdapter, SimSession

with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:
    import gymnasium as gym
    import isaaclab_tasks  # noqa: F401 - registers Isaac Lab vectorized tasks

    task = str(sim.params.get("task", "Isaac-Reach-v0"))
    num_envs = int(sim.params.get("num_envs", 16))
    env = gym.make(task, num_envs=num_envs)
    try:
        def policy(obs):
            # Replace with your trained policy forward pass (Torch / NumPy / list)
            return env.action_space.sample()

        def extract_state(gym_env, obs, info):
            if isinstance(info, dict) and "position" in info:
                return info
            return {}

        IsaacSimAdapter.run_gym_rollout(sim, env, policy, state_extractor=extract_state)
    finally:
        env.close()
