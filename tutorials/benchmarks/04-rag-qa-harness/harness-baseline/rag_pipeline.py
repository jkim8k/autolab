"""Multi-Hop RAG & Citation Groundedness Harness for HotpotQA style benchmarks.

# SWAP POINT: Replace MultiHopRAGHarness.answer() with your retriever, reranker, and LLM reader.
"""
import re

_STOP = {"the", "is", "of", "in", "by", "on", "to", "a", "an", "does", "what", "which", "who", "where", "how", "many", "long", "for"}
_FACT_PATTERNS = (
    ("city", r"located in ([A-Z][a-z]+)"),
    ("quantum", r"deterministic ([0-9]+ms)"),
    ("altitude", r"altitude of ([0-9]+ meters)"),
    ("rfc", r"published in (RFC-[0-9]+)"),
    ("leads", r"led by (Dr\. [A-Z][a-z]+ [A-Z][a-z]+)"),
    ("created", r"created by ([A-Z][a-z]+ [A-Z][a-z]+)"),
    ("vector", r"provides ([0-9]+ vector registers)"),
    ("harbor", r"coast of ([A-Z][a-z]+)"),
    ("retain", r"snapshots for ([0-9]+ days)"),
    ("watt", r"delivers ([0-9]+ watt hours)"),
    ("designed", r"designed by ([A-Z][a-z]+ [A-Z][a-z]+)"),
    ("facility", r"operates the ([A-Z][a-z]+ [A-Z][a-z]+ [A-Z][a-z]+)"),
)


def _toks(text):
    return [t for t in re.findall(r"[a-z0-9-]+", (text or "").lower()) if t not in _STOP]


class MultiHopRAGHarness:
    """Query decomposition + lexical/bridge retrieval + citation grounding check."""

    def __init__(self, cfg, corpus):
        self.cfg = dict(cfg or {})
        self.corpus = list(corpus or [])
        self.decompose = bool(self.cfg.get("query_decompose", False))
        self.top_k = max(1, int(self.cfg.get("top_k", 2)))
        self.rerank = bool(self.cfg.get("rerank", False))
        self.grounding = bool(self.cfg.get("grounding_check", False))
        self.abstain_thr = float(self.cfg.get("abstain_threshold", 0.0))

    def _retrieve(self, query, k):
        qset = set(_toks(query))
        scored = []
        for doc in self.corpus:
            dtoks = set(_toks(doc["title"] + " " + doc["text"]))
            ov = len(qset & dtoks)
            if self.rerank:
                ov += sum(2 for t in _toks(doc["title"]) if t in qset)
            scored.append((ov, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [doc for sc, doc in scored[:k] if sc > 0]

    def _extract_answer(self, question, docs):
        qlow = question.lower()
        for key, pat in _FACT_PATTERNS:
            if key in qlow or (key == "harbor" and "situated" in qlow) or (key == "city" and "city" in qlow):
                for doc in docs:
                    m = re.search(pat, doc["text"])
                    if m:
                        return m.group(1), [doc["doc_id"]]
        return None, []

    def answer(self, question):
        hop1 = self._retrieve(question, self.top_k)
        docs = list(hop1)
        if self.decompose and hop1:
            # 2nd-hop bridge retrieval using entities discovered in hop-1 passages
            bridge_q = " ".join(d["text"] for d in hop1[:2])
            seen = {d["doc_id"] for d in docs}
            for d2 in self._retrieve(bridge_q, self.top_k):
                if d2["doc_id"] not in seen:
                    docs.append(d2)
                    seen.add(d2["doc_id"])
        ans, cites = self._extract_answer(question, docs)
        if ans is not None:
            return {"answer": ans, "citations": cites}
        if self.grounding and self.abstain_thr >= 0.25:
            return {"answer": "UNANSWERABLE", "citations": []}
        # Ungrounded hallucination fallback when grounding_check is off
        fallback = docs[0]["title"] if docs else "unknown"
        return {"answer": fallback, "citations": [docs[0]["doc_id"]] if docs else []}
