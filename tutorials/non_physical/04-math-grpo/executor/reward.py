"""The one judge used for the training reward and for evaluation. Standard library only (Python 3.8+).

Only the final answer field is scored. A completion is well formed when it holds exactly one
<answer>...</answer> pair and its content, ignoring surrounding whitespace, is one integer (-?[0-9]+). Reasoning
and any number outside the answer field are never scored. Missing, repeated, unclosed or nested answer tags, an
empty field, decimals (12.0), fractions, units or several numbers are format failures with reward 0.
"""

import re

OPEN, CLOSE = "<answer>", "</answer>"
INTEGER = re.compile(r"-?[0-9]+")


# SWAP POINT: Replace judge(completion, answer) with your own verifiable reward/format checker.
def judge(completion, answer):
    """{"reward": 1.0 | 0.0, "format_ok": bool, "parsed": int | None, "reason": str} for one completion."""
    if not isinstance(completion, str):
        return _result(False, None, "not_text")
    opens, closes = completion.count(OPEN), completion.count(CLOSE)
    if opens == 0 and closes == 0:
        return _result(False, None, "missing_answer")
    if opens != 1 or closes != 1:
        return _result(False, None, "repeated_or_unbalanced_answer")
    start, end = completion.index(OPEN) + len(OPEN), completion.index(CLOSE)
    if end < start:
        return _result(False, None, "unbalanced_answer")
    content = completion[start:end].strip()
    if not content:
        return _result(False, None, "empty_answer")
    if not INTEGER.fullmatch(content):
        return _result(False, None, "not_an_integer")
    parsed = int(content)
    correct = parsed == int(answer)
    return {"reward": 1.0 if correct else 0.0, "format_ok": True, "parsed": parsed,
            "reason": "correct" if correct else "wrong_value"}


def _result(format_ok, parsed, reason):
    return {"reward": 0.0, "format_ok": format_ok, "parsed": parsed, "reason": reason}


def completion_text(completion):
    """TRL passes plain strings, or chat messages for conversational data."""
    if isinstance(completion, list):
        return "".join(message.get("content", "") for message in completion if isinstance(message, dict))
    return completion


def reward_answer(prompts=None, completions=(), answer=(), **_):
    """TRL reward function: the dataset's answer column arrives as a keyword argument."""
    return [judge(completion_text(c), a)["reward"] for c, a in zip(completions, answer)]
