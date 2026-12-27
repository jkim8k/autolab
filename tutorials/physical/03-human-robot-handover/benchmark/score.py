"""Sealed evaluator for physical/03-human-robot-handover.

# SWAP POINT: Replace evaluate(in_dir, out_dir) to add custom Room or multi-agent grading rules.
"""
import json
import os
from pathlib import Path

from autolab.digest import digest_of
from autolab_p.sim import score_stage


def evaluate(in_dir, out_dir):
    """Verify hash-chained Room transcript integrity and compute retention/authorization metrics."""
    inp, out = Path(in_dir), Path(out_dir)
    msgs = [json.loads(l) for l in (inp / "room.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    transcript_ok, authorized_eps = True, set()
    for idx, msg in enumerate(msgs, 1):
        if msg.get("seq") != idx or msg.get("digest") != digest_of(
            {k: v for k, v in msg.items() if k not in ("at", "digest")}
        ):
            transcript_ok = False
            break
        body = msg.get("body") or {}
        if msg.get("kind") == "authorization" and body.get("approved") is True and body.get("episode"):
            authorized_eps.add(body["episode"])

    eps = [json.loads(l) for l in (inp / "episodes.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    res = score_stage(in_dir=inp, out_dir=out, metric_name="success_rate", secondary_names=("violation_rate",))
    m = res["metrics"]
    m["primary"]["name"] = "retention_rate"
    m["secondary"]["authorized_rate"] = (
        sum(1 for e in eps if e.get("episode_id") in authorized_eps) / len(eps) if eps else 0.0
    )
    if not transcript_ok:
        m["official"] = "not_judged"
        m["not_judged"] = max(1, m["n"])
    (out / "metrics.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return m


if __name__ == "__main__":
    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    evaluate(job / (cfg.get("inputs") or "inputs"), Path(os.environ["AUTOLAB_OUTPUT"]))
