"""Learn a decision threshold from the executor's own samples; more rounds see more samples."""
import json, os, random
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
prior = json.loads((job / "lib" / "prior.json").read_text())
rng = random.Random(int(os.environ["AUTOLAB_SEED"]))
samples = sorted(rng.uniform(prior["low"], prior["high"]) for _ in range(2 * config["params"]["rounds"]))
labelled = [(x, int(x > prior["boundary"])) for x in samples]
candidates = [prior["start"]] + [(a + b) / 2 for a, b in zip(samples, samples[1:])]
best = max(candidates, key=lambda t: (sum(int(x > t) == y for x, y in labelled), -abs(t - prior["start"])))
model = Path(os.environ["AUTOLAB_OUTPUT"], "model")
model.mkdir()
(model / "threshold.json").write_text(json.dumps({"threshold": best, "samples": len(samples)}))
