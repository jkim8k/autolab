"""greedy@1: greedy decoding of the fixed test rows, scored with reward.judge on the answer field only.

The model is inputs/checkpoint (the exec run's sealed output) when the stage has an input, otherwise the runtime's
base model cache (base arm, before phase). Writes AUTOLAB_OUTPUT/metrics.json (autolab.metrics.v1): accuracy with
a Wilson 95% interval, the format failure rate as a secondary metric. Runs offline, without hub kernels.
"""
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1", DO_NOT_TRACK="1",
                  HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false", USE_HUB_KERNELS="NO")
# SWAP POINT: Update MODEL, MAX_NEW_TOKENS, and reward.judge to match your held-out evaluation benchmark.
MODEL, MAX_NEW_TOKENS, BATCH = "qwen2.5-0.5b-instruct", 64, 16


def wilson(k, n, z=1.959963984540054):
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def main():
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    model_dir = job / config["inputs"] / "checkpoint" if config["inputs"] else Path(config["caches"][MODEL])
    rows = [json.loads(line) for line in (job / config["data"][0]).read_text().splitlines() if line.strip()]

    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from reward import judge

    cuda = torch.cuda.is_available()
    device, dtype = ("cuda", torch.bfloat16) if cuda else ("cpu", torch.float32)
    tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
    tokenizer.padding_side = "left"
    model = AutoModelForCausalLM.from_pretrained(str(model_dir), dtype=dtype).to(device)
    model.eval()
    texts = []
    with torch.no_grad():
        for start in range(0, len(rows), BATCH):
            batch = tokenizer([r["prompt"] for r in rows[start:start + BATCH]], return_tensors="pt",
                              padding=True).to(device)
            output = model.generate(**batch, max_new_tokens=MAX_NEW_TOKENS, do_sample=False,
                                    pad_token_id=tokenizer.pad_token_id)
            texts += tokenizer.batch_decode(output[:, batch["input_ids"].shape[1]:], skip_special_tokens=True)
    judged = [judge(text, row["answer"]) for text, row in zip(texts, rows)]
    n = len(judged)
    correct = sum(j["reward"] == 1.0 for j in judged)
    failures = sum(not j["format_ok"] for j in judged)
    low, high = wilson(correct, n)
    Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps({
        "schema": "autolab.metrics.v1", "primary": {"name": "accuracy", "value": correct / n},
        "secondary": {"format_failure_rate": failures / n}, "n": n, "not_judged": 0,
        "interval": {"kind": "wilson95", "low": low, "high": high}}))
    Path(os.environ["AUTOLAB_OUTPUT"], "samples.json").write_text(json.dumps({
        "model": "checkpoint" if config["inputs"] else MODEL, "reasons": dict(Counter(j["reason"] for j in judged)),
        "samples": [{"id": r["id"], "completion": t, **j} for r, t, j in list(zip(rows, texts, judged))[:20]]},
        indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
