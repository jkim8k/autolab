# Benchmark 04: HotpotQA Style Multi-Hop RAG & Groundedness Harness (`benchmarks/04-rag-qa-harness`)

## Overview
Evaluates a **multi-hop RAG harness** (`MultiHopRAGHarness`) across a fast **`evidence_tier: smoke` micro-suite of 16 questions (`8 dev` + `8 held_out`, including unanswerable traps)** in ~5 seconds. Tracks `exact_f1`, `dev_f1`, `held_out_f1`, `generalization_gap`, `groundedness`, and `ungrounded_rate`. Swap in your vector retriever, reranker, and grounded LLM reader before promoting to `evidence_tier: real`.

## Module Layout
- `harness-baseline/rag_pipeline.py` (`rag-harness@1`): Single-hop lexical lookup without abstention.
- `harness-verified/rag_pipeline.py` (`rag-harness@2`): 2-hop bridge decomposition + reranking + citation grounding (`SWAP POINT`).
- `benchmark/score.py` & `benchmark/data/corpus_qa.json`: Immutable multi-hop corpus and groundedness grader.

## Quick Run
```sh
autolab-p setup benchmarks/04-rag-qa-harness --run-baseline
```

## Adapt to Your Own Project (Swap Table)
| File | Symbol | What to replace |
|---|---|---|
| `harness-verified/rag_pipeline.py` | `MultiHopRAGHarness.answer` | Connect your vector DB, reranker, and grounded LLM reader |
| `benchmark/data/corpus_qa.json` | `corpus / questions` | Replace with your docs or a HotpotQA slice |
| `benchmark/score.py` | `evaluate` | Customize faithfulness and abstention scoring |

## Opt-In Real External LLM Hook
Set `AUTOLAB_HARNESS_API_URL` (plus `AUTOLAB_HARNESS_API_KEY` and `AUTOLAB_HARNESS_MODEL`) to run a real OpenAI-compatible LLM reader over retrieved passages; failures raise `harness_llm_error` immediately (zero silent fallback).
