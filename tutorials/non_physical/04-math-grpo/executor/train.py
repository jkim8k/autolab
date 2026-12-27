"""grpo@1: GRPO training with TRL on the fixed arithmetic train split; writes the checkpoint, never scores it (I6).

Ported from Gen 1 tutorials/math-grpo (gpu_train.py, train_grpo.py) without the before/after evaluation, which is
the benchmark's job now. Inputs: AUTOLAB_CONFIG (params, seed, caches), AUTOLAB_SEED; the base model is the
runtime cache qwen2.5-0.5b-instruct (read-only); data/train.jsonl is this executor's own file. Output under
AUTOLAB_OUTPUT: checkpoint/ (model and tokenizer) and train-record.json. Runs offline, without hub kernels.
"""
import hashlib
import json
import os
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1", DO_NOT_TRACK="1",
                  HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false", USE_HUB_KERNELS="NO")
# SWAP POINT: Replace MODEL cache name, TRAIN_SHA256, and GRPOConfig/GRPOTrainer below for your own LLM & dataset.
MODEL = "qwen2.5-0.5b-instruct"
TRAIN_SHA256 = "6392b0779855e059856217343530a183b0b429828772e6ab23832c360169d4e3"


def main():
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
    params, seed = config["params"], int(os.environ["AUTOLAB_SEED"])
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    data = (HERE / "data" / "train.jsonl").read_bytes()
    if hashlib.sha256(data).hexdigest() != TRAIN_SHA256:
        raise SystemExit("data/train.jsonl does not match its pinned sha256")
    model = config["caches"][MODEL]

    import datasets
    import torch
    import transformers
    import trl
    from transformers import TrainerCallback
    from trl import GRPOConfig, GRPOTrainer
    from reward import reward_answer

    cuda = torch.cuda.is_available()
    rows = [json.loads(line) for line in data.decode().splitlines() if line.strip()][:params["train_rows"]]
    dataset = datasets.Dataset.from_list([{"prompt": r["prompt"], "answer": r["answer"]} for r in rows])
    marks = []

    class Clock(TrainerCallback):
        def on_step_end(self, args, state, control, **kwargs):
            if cuda:
                torch.cuda.synchronize()
            marks.append(time.time())

    trainer_args = {"learning_rate": params["learning_rate"], "max_steps": params["max_steps"],
                    "per_device_train_batch_size": params["batch_size"], "num_generations": params["num_generations"],
                    "max_completion_length": params["max_completion_length"], "temperature": params["temperature"],
                    "beta": params["beta"], "logging_steps": params["logging_steps"], "seed": seed,
                    **({"bf16": True} if cuda else {"use_cpu": True})}
    grpo = GRPOConfig(output_dir=str(out / "trainer"), report_to="none", save_strategy="no", **trainer_args)
    trainer = GRPOTrainer(model=model, reward_funcs=[reward_answer], args=grpo, train_dataset=dataset,
                          callbacks=[Clock()])
    begun = time.time()
    result = trainer.train()
    steps = [b - a for a, b in zip([begun] + marks[:-1], marks)]
    checkpoint = out / "checkpoint"
    trainer.save_model(str(checkpoint))
    trainer.processing_class.save_pretrained(str(checkpoint))
    import shutil
    shutil.rmtree(out / "trainer", ignore_errors=True)
    record = {"schema": "math-grpo.train.v1", "seed": seed, "params": params, "rows": len(rows),
              "train_sha256": TRAIN_SHA256, "global_step": result.global_step, "training_loss": result.training_loss,
              "seconds": time.time() - begun, "step_seconds_median": statistics.median(steps[1:] or steps or [0]),
              "device": torch.cuda.get_device_name(0) if cuda else "cpu",
              "max_memory_reserved_mib": torch.cuda.max_memory_reserved() / 2 ** 20 if cuda else None,
              "versions": {"python": sys.version.split()[0], "torch": torch.__version__,
                           "transformers": transformers.__version__, "trl": trl.__version__,
                           "datasets": datasets.__version__},
              "log_history": trainer.state.log_history}
    (out / "train-record.json").write_text(json.dumps(record, indent=1, sort_keys=True, default=str) + "\n")
    print(json.dumps({k: record[k] for k in ("seed", "global_step", "training_loss", "device")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
