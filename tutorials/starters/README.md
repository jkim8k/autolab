# Easy Starters (`tutorials/starters/`, 5 Templates)

Gentle 2–5 second templates for learning AutoLab's hypothesis → code patch → pre-registered A/B → safety audit workflow:

1. [`starters/01-linear-ab`](01-linear-ab/) — Fastest 2 s A/B regression test (`executor/model.py`).
2. [`starters/02-sgd-ablation`](02-sgd-ablation/) — Multi-seed `before_after` ablation & stage reuse (`executor/model.py`).
3. [`starters/03-reach-safety-sim`](03-reach-safety-sim/) — 2-DOF safety interlocks, `trajectory.svg`, and Auto Mode starter (`policy-safe/policy.py`, installed by default).
4. [`starters/04-mujoco-control`](04-mujoco-control/) — MuJoCo physics control + `real_robot` fail-closed clearance gate (`executor/policy.py`).
5. [`starters/05-isaac-sim-control`](05-isaac-sim-control/) — Isaac Sim sandboxed container + USD Articulation (`executor/policy.py`).

Run any starter in one command:
```sh
autolab-p setup starters/03-reach-safety-sim --run-baseline
```
