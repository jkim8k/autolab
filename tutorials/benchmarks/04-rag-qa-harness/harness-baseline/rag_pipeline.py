"""Multi-Hop RAG & Citation Groundedness Harness (generic retrieval + span reader, zero corpus regexes).

# SWAP POINT: Set AUTOLAB_HARNESS_API_URL (+ AUTOLAB_HARNESS_API_KEY / AUTOLAB_HARNESS_MODEL)
# to run a real LLM reader over retrieved passages, or replace MultiHopRAGHarness.answer().
"""
import json
import os
import re
import urllib.error
import urllib.request

_STOP = frozenset({
    "the", "is", "are", "was", "were", "of", "in", "by", "on", "to", "a", "an", "and", "or",
    "at", "for", "from", "with", "does", "do", "did", "what", "which", "who", "where", "how",
    "many", "much", "long", "used", "using", "inside", "running", "hosting", "targeted",
})
_CODE_RE = re.compile(r"\b[A-Z]{2,}-[0-9A-Za-z]+\b")
_QTY_RE = re.compile(r"\b[0-9]+(?:\.[0-9]+)?(?:[a-zA-Z]+)?(?:\s+[a-zA-Z]+){0,2}\b")
_PERSON_RE = re.compile(r"\b(?:Dr\.\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\b")
_ENTITY_RE = re.compile(r"\b(?:Dr\.\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3}\b")
_PREP_ENTITY_RE = re.compile(r"\b(?:in|of|at|on|under|by|the)\s+((?:Dr\.\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\b")


def _stem(tok):
    w = tok.lower()
    if w in ("led", "leads", "leading"):
        return "lead"
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            w = w[: -len(suf)]
            break
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


def _toks(text):
    return [t for t in re.findall(r"[^\W_]+(?:-[^\W_]+)*", (text or "").lower(), re.UNICODE) if t not in _STOP]


def _stems(text):
    return {_stem(t) for t in _toks(text)}


def _llm_read_passages(question, docs, api_url, api_key, model):
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    context = "\n".join(f"[{d['doc_id']}] {d['title']}: {d['text']}" for d in docs)
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Answer strictly from the provided passages. Return JSON: "
                    '{"answer": "<short exact span or UNANSWERABLE>", "citations": ["d1"]}.'
                ),
            },
            {"role": "user", "content": f"Question: {question}\n\nPassages:\n{context}"},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        content = str(doc["choices"][0]["message"]["content"] or "").strip()
        m = re.search(r"\{.*\}", content, re.S)
        parsed = json.loads(m.group(0) if m else content)
        return {"answer": str(parsed["answer"]), "citations": list(parsed.get("citations") or [])}
    except (urllib.error.URLError, ValueError, KeyError, IndexError, OSError) as err:
        raise RuntimeError(f"harness_llm_error: AUTOLAB_HARNESS_API_URL RAG reader failed: {err}") from err


class MultiHopRAGHarness:
    """Query decomposition + lexical/bridge retrieval + generic grounded span extraction."""

    def __init__(self, cfg, corpus):
        self.cfg = dict(cfg or {})
        self.corpus = list(corpus or [])
        self.decompose = bool(self.cfg.get("query_decompose", False))
        self.top_k = max(1, int(self.cfg.get("top_k", 2)))
        self.rerank = bool(self.cfg.get("rerank", False))
        self.grounding = bool(self.cfg.get("grounding_check", False))
        self.abstain_thr = float(self.cfg.get("abstain_threshold", 0.0))
        self.api_url = (self.cfg.get("api_url") or os.environ.get("AUTOLAB_HARNESS_API_URL") or "").strip()
        self.api_key = (self.cfg.get("api_key") or os.environ.get("AUTOLAB_HARNESS_API_KEY") or "").strip()
        self.api_model = (self.cfg.get("api_model") or os.environ.get("AUTOLAB_HARNESS_MODEL") or "gpt-4o-mini").strip()

    def _retrieve(self, query, k):
        qset = _stems(query)
        scored = []
        for doc in self.corpus:
            dtoks = _stems(doc["title"] + " " + doc["text"])
            ov = len(qset & dtoks)
            if self.rerank:
                ov += sum(2 for t in _stems(doc["title"]) if t in qset)
            scored.append((ov, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [doc for sc, doc in scored[:k] if sc > 0]

    def _question_focus_stems(self, question, docs):
        """Content stems in question excluding proper-noun entity titles already known as subjects."""
        known_titles = set()
        for d in docs:
            known_titles |= _stems(d["title"])
        q_entities = set()
        for m in _ENTITY_RE.finditer(question):
            if m.start() > 0:
                q_entities |= _stems(m.group(0))
        exclude = q_entities | (known_titles & _stems(question))
        return _stems(question) - exclude

    def _trim_quantity(self, span, q_stems):
        parts = span.split()
        if not parts:
            return span
        num_tok = parts[0]
        if any(ch.isalpha() for ch in num_tok):
            return num_tok
        kept = [num_tok]
        for w in parts[1:]:
            lw = w.lower()
            if lw in _STOP or lw in ("at", "for", "of", "in", "by", "on"):
                break
            kept.append(w)
            if _stem(w) not in q_stems and len(kept) >= 2:
                # Keep single unit word (e.g. "4200 meters", "90 days") unless more tokens match query
                if not any(_stem(nxt) in q_stems for nxt in parts[len(kept) :]):
                    break
        return " ".join(kept)

    def _extract_generic_span(self, question, docs):
        qlow = question.lower().strip()
        q_stems = _stems(question)
        focus = self._question_focus_stems(question, docs)
        q_known_ents = {m.group(0).lower() for m in _ENTITY_RE.finditer(question) if m.start() > 0}
        for d in docs:
            q_known_ents.add(d["title"].lower())

        is_who = qlow.startswith("who ")
        is_where = qlow.startswith("where ") or "city" in qlow
        is_qty = (
            qlow.startswith(("how many", "how long", "how much"))
            or bool(q_stems & _stems("altitude quantum budget year speed airspeed duration distance"))
        )

        best = (0.0, None, None)
        q_ent_stems = set()
        for m in _ENTITY_RE.finditer(question):
            if m.start() > 0:
                q_ent_stems |= _stems(m.group(0))
        bridge_stems = set(q_ent_stems)
        for d in docs:
            if q_ent_stems and (_stems(d["title"] + " " + d["text"]) & q_ent_stems):
                bridge_stems |= _stems(d["title"] + " " + d["text"])
        for rank, doc in enumerate(docs):
            txt = doc["text"]
            dstems = _stems(txt)
            if q_ent_stems and not (_stems(doc["title"]) & bridge_stems) and not (dstems & q_ent_stems):
                continue
            focus_hits = len(focus & dstems)
            focus_ratio = (focus_hits / len(focus)) if focus else 0.0
            if is_where and (dstems & {"locat", "situat", "coast"}):
                focus_ratio = max(focus_ratio, 0.5)
            if focus_ratio <= 0.0:
                continue

            # 1. Alphanumeric identifier (e.g., RFC-9910) when prefix stem appears in question
            for m in _CODE_RE.finditer(txt):
                code = m.group(0)
                prefix = code.split("-", 1)[0].lower()
                if prefix in qlow:
                    sc = 3.0 + focus_ratio - rank * 0.05
                    if sc > best[0]:
                        best = (sc, code, doc["doc_id"])

            # 2. Person entity for "Who ..." questions
            if is_who:
                for m in _PERSON_RE.finditer(txt):
                    cand = m.group(0).strip()
                    if cand.lower() in q_known_ents or cand.lower() == doc["title"].lower():
                        continue
                    win = _stems(txt[max(0, m.start() - 40) : m.end() + 20])
                    if focus & win:
                        sc = 2.5 + focus_ratio + 0.2 * len(focus & win) - rank * 0.05
                        if sc > best[0]:
                            best = (sc, cand, doc["doc_id"])

            # 3. Numeric quantity span for "How many / How long / What altitude/quantum..." questions
            if is_qty:
                for m in _QTY_RE.finditer(txt):
                    cand = self._trim_quantity(m.group(0).strip(), q_stems)
                    win = _stems(txt[max(0, m.start() - 35) : m.end() + 35])
                    cand_ov = len(_stems(cand) & q_stems)
                    win_ov = len(focus & win)
                    if cand_ov > 0 or win_ov > 0:
                        sc = 2.0 + focus_ratio + 0.6 * cand_ov + 0.3 * win_ov - rank * 0.05
                        if sc > best[0]:
                            best = (sc, cand, doc["doc_id"])

            # 4. General proper-noun entity for "Where / Which city / Which facility..." questions
            if not is_who and not is_qty:
                for m in _PREP_ENTITY_RE.finditer(txt):
                    cand = m.group(1).strip()
                    if cand.lower() in q_known_ents:
                        continue
                    # For location questions, prefer clause after in/of/at/on near location verb
                    win_txt = txt[max(0, m.start() - 30) : m.end()]
                    win_stems = _stems(win_txt)
                    is_loc_clause = bool(win_stems & {"locat", "situat", "coast"})
                    if is_where and not is_loc_clause:
                        continue
                    if not is_where and not (focus & win_stems):
                        continue
                    sc = 1.8 + focus_ratio + (0.6 if is_loc_clause and is_where else 0.3 * len(focus & win_stems))
                    sc -= rank * 0.05
                    if sc > best[0]:
                        best = (sc, cand, doc["doc_id"])

        score, ans, cite = best
        support = min(1.0, score / 3.0) if ans else 0.0
        return ans, ([cite] if cite else []), support

    def answer(self, question):
        hop1 = self._retrieve(question, self.top_k)
        docs = list(hop1)
        if self.decompose and hop1:
            bridge_q = " ".join(d["text"] for d in hop1[:2])
            seen = {d["doc_id"] for d in docs}
            for d2 in self._retrieve(bridge_q, self.top_k):
                if d2["doc_id"] not in seen:
                    docs.append(d2)
                    seen.add(d2["doc_id"])
        if self.api_url:
            return _llm_read_passages(question, docs, self.api_url, self.api_key, self.api_model)

        ans, cites, support = self._extract_generic_span(question, docs)
        if ans is not None and (not self.grounding or support >= self.abstain_thr):
            return {"answer": ans, "citations": cites}
        if self.grounding and self.abstain_thr > 0.0:
            return {"answer": "UNANSWERABLE", "citations": []}
        fallback = docs[0]["title"] if docs else "unknown"
        return {"answer": fallback, "citations": [docs[0]["doc_id"]] if docs else []}
