from typing import List, Dict, Any
from db import get_vector_db
from openai import OpenAI
import os
import math
import time

client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

def _embed_model() -> str:
    return os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")

def _short(x: str | None, n: int = 6) -> str:
    if not x:
        return "None"
    x = str(x)
    return (x[:n] + "...") if len(x) > n else x

def _cosine(a: List[float], b: List[float]) -> float:
    # cosine = dot(a,b) / (||a||*||b||)
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    return dot / denom if denom else 0.0

print("[rag] boot", {"embed_model": _embed_model(), "has_key": bool(os.getenv("OPENAI_API_KEY"))})

def rag_search(
    *,
    business_id: str,
    question: str,
    top_k: int = 6,
) -> Dict[str, Any]:
    t0 = time.time()
    db = get_vector_db()

    print("[rag] search_start", {
        "business_id": _short(business_id),
        "q_chars": len(question or ""),
        "top_k": top_k,
    })

    # 1) embed query
    try:
        emb_resp = client.embeddings.create(
            model=_embed_model(),
            input=[question],
        )
        q_emb = emb_resp.data[0].embedding
        print("[rag] embedded", {"dim": len(q_emb)})
    except Exception as e:
        print("[rag] ERR_EMBED", {"business_id": _short(business_id), "err": repr(e)})
        raise

    # 2) fetch vectors for this business (MVP: in-memory scoring)
    try:
        cursor = db["vectors"].find(
            {"business_id": business_id},
            {
                "embedding": 1,
                "text": 1,
                "kind": 1,
                "chunk_id": 1,
                "file_id": 1,
                "source_type": 1,
                "chunk_index": 1,
            },
        )
        vecs = list(cursor)
        print("[rag] vec_fetch", {"business_id": _short(business_id), "n_vecs": len(vecs)})
    except Exception as e:
        print("[rag] ERR_DB_VECTORS", {"business_id": _short(business_id), "err": repr(e)})
        raise

    scored = []
    dim_mismatch_logged = False

    for v in vecs:
        emb = v.get("embedding")
        if not emb:
            continue

        # dimension mismatch guard (log once)
        if len(emb) != len(q_emb):
            if not dim_mismatch_logged:
                print("[rag] WARN_DIM_MISMATCH", {
                    "business_id": _short(business_id),
                    "q_dim": len(q_emb),
                    "vec_dim": len(emb),
                })
                dim_mismatch_logged = True
            continue

        score = _cosine(q_emb, emb)
        scored.append((score, v))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[: max(1, min(top_k, 50))]

    print("[rag] scored", {"n_scored": len(scored), "returning": len(top)})

    matches = []
    for score, v in top:
        matches.append(
            {
                "score": score,
                "kind": v.get("kind"),
                "chunk_id": v.get("chunk_id"),
                "file_id": v.get("file_id"),
                "source_type": v.get("source_type"),
                "chunk_index": v.get("chunk_index"),
                "text": v.get("text"),
            }
        )

    elapsed_ms = int((time.time() - t0) * 1000)
    print("[rag] search_done", {"ms": elapsed_ms})

    return {"question": question, "matches": matches}


def rag_answer(
    *,
    question: str,
) -> Dict[str, Any]:
    """
    Tool for answering any queries about ChatPay.
    """
    t0 = time.time()

    business_id = "594a7f6a-2a38-4e1d-bb6f-d26a09a2a606"
    top_k = 6
    model = "gpt-4.1-mini"

    print("[rag] answer_start", {"q_chars": len(question or ""), "top_k": top_k, "model": model})

    db = get_vector_db()

    # fetch agent config (optional)
    try:
        cfg = db["agent_config"].find_one({"_id": business_id}) or {}
        tone = cfg.get("tone") or "helpful"
        do_rules = cfg.get("do_instructions") or ""
        dont_rules = cfg.get("dont_instructions") or ""
    except Exception as e:
        print("[rag] ERR_DB_CFG", {"business_id": _short(business_id), "err": repr(e)})
        cfg = {}
        tone, do_rules, dont_rules = "helpful", "", ""

    # FYI: currently unused (log once per call so you notice)
    if tone or do_rules or dont_rules:
        print("[rag] WARN_UNUSED_CFG", {
            "tone": tone,
            "has_do": bool(do_rules),
            "has_dont": bool(dont_rules),
        })

    search = rag_search(business_id=business_id, question=question, top_k=top_k)
    matches = search["matches"]

    context = "\n\n".join(
        [f"[Match {i+1} | score={m['score']:.3f}] {m['text']}" for i, m in enumerate(matches)]
    )

    prompt = (
        "Use ONLY the provided context. If the answer isn't in the context, say you don't know. Be consise\n\n"
        f"QUESTION:\n{question}\n\n"
        f"CONTEXT:\n{context}"
    )

    print("[rag] llm_start", {"ctx_chars": len(context), "prompt_chars": len(prompt)})

    try:
        resp = client.responses.create(
            model=model,
            input=prompt,
        )
    except Exception as e:
        print("[rag] ERR_LLM", {"err": repr(e)})
        raise

    # output parsing (guarded)
    output_text = getattr(resp, "output_text", None)
    if not output_text:
        try:
            output_text = resp.output[0].content[0].text
        except Exception as e:
            print("[rag] ERR_OUTPUT_PARSE", {"err": repr(e)})
            raise

    elapsed_ms = int((time.time() - t0) * 1000)
    print("[rag] llm_done", {"out_chars": len(output_text or ""), "ms": elapsed_ms})

    return {
        "question": question,
        "answer": output_text,
    }


"""
if __name__ == "__main__":
    result = rag_answer(
        question="Whats chatpay",
    )
    print(result["answer"])
"""
