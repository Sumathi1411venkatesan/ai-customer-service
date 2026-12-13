"""Step 2: Knowledge base for bank policies.

Pipeline:
  question -> hybrid search (keyword BM25 + meaning/vector) on CURRENT, ALLOWED documents
           -> rerank (LLM scores the best 10, keeps the top 3)
           -> confidence check (weak match = hand over to a human)
           -> grounded answer with citations (citations are verified)

Try it:  python knowledge/kb.py "What is the fee for a replacement debit card?"
"""
import hashlib
import json
import math
import re
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
ROOT = Path(__file__).resolve().parent
DOCS_DIR = ROOT / "docs"
CACHE = ROOT / "index" / "embeddings.json"

EMBED_MODEL = "text-embedding-3-small"
CHAT_MODEL = "gpt-4o-mini"
CANDIDATES = 10      # results sent to the reranker
TOP_K = 3            # results used for the answer
MIN_SCORE = 6        # reranker score (0-10) needed to answer; below this we hand over
HANDOFF_MSG = ("I don't have a confirmed answer for that in our policies. "
               "I'll connect you with an agent who can help.")

client = OpenAI()


# ---------------- 1. Load documents and split into chunks ----------------
def parse_doc(path):
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError(f"{path.name}: missing metadata header")
    meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    meta["version"] = int(meta["version"])
    meta["file"] = path.name
    return meta, m.group(2)


def load_chunks():
    """One chunk per '## ' section, keeping the document metadata on every chunk."""
    chunks = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        meta, body = parse_doc(path)
        for part in re.split(r"\n(?=## )", body.strip()):
            lines = part.strip().splitlines()
            section = lines[0].lstrip("# ").strip()
            content = "\n".join(lines[1:]).strip()
            chunks.append({
                "id": f"{meta['doc_id']}-v{meta['version']}#{section.lower().replace(' ', '_')}",
                "doc_id": meta["doc_id"], "title": meta["title"], "version": meta["version"],
                "effective_date": meta["effective_date"], "audience": meta["audience"],
                "category": meta["category"], "section": section,
                # Title + section go into the searchable text, so "replacement card fee" finds the fee table
                "text": f"{meta['title']} - {section}\n{content}",
            })
    return chunks


# ---------------- 2. Filters: right version, right audience ----------------
def current_versions(chunks, as_of):
    """For each document keep only the latest version already in force on as_of.
    Old versions (superseded) and future versions (not yet effective) are dropped."""
    best = {}
    for c in chunks:
        if c["effective_date"] <= as_of:
            best[c["doc_id"]] = max(best.get(c["doc_id"], 0), c["version"])
    return [c for c in chunks if best.get(c["doc_id"]) == c["version"]]


def allowed(chunks, audience):
    if audience == "staff":
        return chunks                                     # staff see public + internal
    return [c for c in chunks if c["audience"] == "public"]  # customers see public only


# ---------------- 3. Embeddings with a cache (only new or changed text is embedded) ----------------
def _key(text):
    return hashlib.sha256((EMBED_MODEL + text).encode()).hexdigest()[:16]


def embed_chunks(chunks):
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    missing = [c for c in chunks if _key(c["text"]) not in cache]
    if missing:
        resp = client.embeddings.create(model=EMBED_MODEL, input=[c["text"] for c in missing])
        for c, d in zip(missing, resp.data):
            cache[_key(c["text"])] = d.embedding
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(cache))
    return np.array([cache[_key(c["text"])] for c in chunks], dtype=np.float32), len(missing)


# ---------------- 4. Hybrid search ----------------
WORD = re.compile(r"[a-z0-9]+")


def tokens(text):
    return WORD.findall(text.lower())


def bm25_rank(question, chunks, k1=1.5, b=0.75):
    docs = [tokens(c["text"]) for c in chunks]
    avg = sum(map(len, docs)) / len(docs)
    n = len(docs)
    scores = []
    for d in docs:
        s = 0.0
        for q in set(tokens(question)):
            df = sum(1 for x in docs if q in x)
            if df == 0:
                continue
            tf = d.count(q)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            s += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(d) / avg))
        scores.append(s)
    return [i for i in np.argsort(scores)[::-1] if scores[i] > 0]


def vector_rank(question, matrix):
    q = np.array(client.embeddings.create(model=EMBED_MODEL, input=[question]).data[0].embedding,
                 dtype=np.float32)
    sims = matrix @ q / (np.linalg.norm(matrix, axis=1) * np.linalg.norm(q) + 1e-9)
    return list(np.argsort(sims)[::-1])


def hybrid_search(question, chunks, matrix, k=CANDIDATES):
    """Reciprocal Rank Fusion: a chunk ranked high in either list rises to the top."""
    fused = {}
    for ranking in (bm25_rank(question, chunks), vector_rank(question, matrix)):
        for rank, i in enumerate(ranking[:20]):
            fused[int(i)] = fused.get(int(i), 0) + 1 / (60 + rank + 1)
    order = sorted(fused, key=fused.get, reverse=True)[:k]
    return [chunks[i] for i in order]


# ---------------- 5. Rerank ----------------
def rerank(question, candidates):
    listing = "\n\n".join(f"[{i}] {c['text']}" for i, c in enumerate(candidates))
    prompt = ("Score how well each passage answers the customer's question, from 0 (unrelated) "
              "to 10 (directly answers it). Return JSON: {\"scores\": [{\"i\": 0, \"score\": 7}, ...]}"
              f"\n\nQuestion: {question}\n\nPassages:\n{listing}")
    r = client.chat.completions.create(model=CHAT_MODEL, temperature=0,
                                       response_format={"type": "json_object"},
                                       messages=[{"role": "user", "content": prompt}])
    scores = {s["i"]: float(s["score"]) for s in json.loads(r.choices[0].message.content).get("scores", [])
              if isinstance(s.get("i"), int) and 0 <= s["i"] < len(candidates)}
    ranked = sorted(range(len(candidates)), key=lambda i: scores.get(i, 0), reverse=True)
    return [(candidates[i], scores.get(i, 0)) for i in ranked]


# ---------------- 6. Grounded answer with verified citations ----------------
def generate(question, top):
    context = "\n\n".join(f"[S{n}] ({c['title']} v{c['version']}, {c['section']})\n{c['text']}"
                          for n, (c, _) in enumerate(top, 1))
    system = ("You are Horizon Bank's customer service assistant. Answer ONLY from the sources. "
              "Keep it short and clear. Put the source tag like [S1] after each fact. "
              "If the sources do not answer the question, reply exactly: NOT_FOUND")
    r = client.chat.completions.create(model=CHAT_MODEL, temperature=0, messages=[
        {"role": "system", "content": system},
        {"role": "user", "content": f"Sources:\n{context}\n\nQuestion: {question}"}])
    return r.choices[0].message.content.strip()


def ask_kb(question, audience="customer", as_of=None):
    t0 = time.perf_counter()
    as_of = as_of or date.today().isoformat()
    chunks = allowed(current_versions(load_chunks(), as_of), audience)
    matrix, new = embed_chunks(chunks)
    candidates = hybrid_search(question, chunks, matrix)
    ranked = rerank(question, candidates) if candidates else []
    top = [(c, s) for c, s in ranked[:TOP_K] if s >= MIN_SCORE]

    result = {"question": question, "audience": audience, "as_of": as_of,
              "best_score": ranked[0][1] if ranked else 0, "embedded_now": new}
    if not top:  # confidence check failed: do not guess
        return {**result, "answer": HANDOFF_MSG, "sources": [], "handoff": True,
                "reason": "low_confidence", "latency_ms": round((time.perf_counter() - t0) * 1000)}

    answer = generate(question, top)
    cited = sorted({int(n) for n in re.findall(r"\[S(\d+)\]", answer)})
    valid = [n for n in cited if 1 <= n <= len(top)]
    if answer.startswith("NOT_FOUND") or not valid:  # no proof in the sources = do not send it
        return {**result, "answer": HANDOFF_MSG, "sources": [], "handoff": True,
                "reason": "not_found" if answer.startswith("NOT_FOUND") else "no_valid_citation",
                "latency_ms": round((time.perf_counter() - t0) * 1000)}

    answer = re.sub(r"\[S(\d+)\]", lambda m: m.group(0) if int(m.group(1)) in valid else "", answer)
    sources = [{"tag": f"S{n}", "doc": top[n - 1][0]["title"], "version": top[n - 1][0]["version"],
                "effective_date": top[n - 1][0]["effective_date"], "section": top[n - 1][0]["section"],
                "score": top[n - 1][1]} for n in valid]
    return {**result, "answer": answer, "sources": sources, "handoff": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000)}


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "What is the fee for a replacement debit card?"
    out = ask_kb(q)
    print("\nQ:", q)
    print("A:", out["answer"])
    for s in out["sources"]:
        print(f"   {s['tag']}: {s['doc']} v{s['version']} (effective {s['effective_date']}) > {s['section']}"
              f"  score={s['score']}")
    print(f"handoff={out['handoff']}  best_score={out['best_score']}  {out['latency_ms']} ms")
