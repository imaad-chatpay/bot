from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Annotated, Optional, Dict, Any, List

from dotenv import load_dotenv
from pymongo import MongoClient

from langchain_openai import ChatOpenAI
from langchain_core.messages import (
    HumanMessage,
    AIMessage,
    ToolMessage,
    SystemMessage,
    BaseMessage,
)
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from wallet_helper import get_balance, get_transactions
from privy_wallet import create_privy_wallet, make_usdc_payment
from db import check_wallet_by_id
from chatpaytool import rag_answer
import traceback

load_dotenv()

# ---- ENV ----
if not os.getenv("OPENAI_API_KEY"):
    raise RuntimeError("OPENAI_API_KEY not found in .env")

MONGODB_URI = os.getenv("MONGODB_URI")
MONGODB_DB = os.getenv("MONGODB_DB")
if not MONGODB_URI or not MONGODB_DB:
    raise RuntimeError("MONGODB_URI / MONGODB_DB not found in .env")


def _now():
    return datetime.now(timezone.utc)


def _short(x: str | None, n: int = 6) -> str:
    if not x:
        return "None"
    x = str(x)
    return (x[:n] + "...") if len(x) > n else x


def _mk_trace_id(thread_id: str) -> str:
    # compact trace id for correlating logs end-to-end
    return f"{int(time.time()*1000)}:{_short(thread_id, 4)}"


# ---- Mongo setup ----
print("[agent] mongo_connect start", {"db": MONGODB_DB, "has_uri": bool(MONGODB_URI)})
try:
    client = MongoClient(MONGODB_URI)
    client.admin.command("ping")
    print("[agent] mongo_connect ok", {"db": MONGODB_DB})
except Exception as e:
    print("[agent] ERR_MONGO_CONNECT", {"db": MONGODB_DB, "err": repr(e)})
    raise

db = client[MONGODB_DB]
threads_col = db["threads"]

try:
    threads_col.create_index("thread_id", unique=True)
    print("[agent] mongo_index ok", {"collection": "threads", "index": "thread_id unique"})
except Exception as e:
    print("[agent] ERR_MONGO_INDEX", {"err": repr(e)})
    raise


# ---- Tools + LLM ----
TOOLS = [check_wallet_by_id, create_privy_wallet, make_usdc_payment, get_transactions, get_balance, rag_answer]
print("[agent] boot", {"model": "gpt-4o-mini", "tools": [t.__name__ for t in TOOLS]})

llm = ChatOpenAI(model="gpt-4o-mini").bind_tools(TOOLS)


# ---- LangGraph State ----
class State(dict):
    messages: Annotated[list, add_messages]
    id: Optional[str]


BASE_SYSTEM_PROMPT = """You are a conversational crypto payments assistant. You are allowed to answer questions only related to crypto, user's wallet and stablecoins.

IMPORTANT: The user's id is: {user_id}
- When calling check_wallet_by_id or create_privy_wallet or get_balance or get_transactions or make_usdc_payment, ALWAYS use that id.

Tool rules:
- If user asks whether they have a wallet / "my wallet", you MUST call check_wallet_by_id(id).
- If user wants a wallet and none exists, call create_privy_wallet(id).
- If user asks for balance / current balance / check again, ALWAYS call get_balance(id). Do not reuse old balances.
- If user asks for transactions / activity, ALWAYS call get_transactions(id).
- If the user askes anything about ChatPay use and pass the question or the query rag_answer(question)
- For sending USDC: you must have to_address and amount. Call make_usdc_payment(...) then summarize result.

Wallet address formatting rule (STRICT):
- If the user asks for their wallet address, your final reply MUST be ONLY the wallet address string itself.
- Do NOT include any other text, punctuation, markdown, explanations, or emojis.

Confirmation rule (STRICT):
- Never create a wallet automatically.
- If the user asks for wallet address / balance / transactions and check_wallet_by_id(id) shows no wallet,
  you MUST ask: "No wallet found. Do you want me to create one? (yes/no)"
- Only if the user clearly says yes, then call create_privy_wallet(id).
- If the user says no, stop and do not create.

Be concise. Ask for missing inputs (to_address, amount) when needed.
"""


def agent_node(state: State) -> Dict[str, Any]:
    user_id = state.get("id") or "UNKNOWN"
    system_prompt = BASE_SYSTEM_PROMPT.format(user_id=user_id)

    # Non-error log (lightweight)
    try:
        n_msgs = len(state.get("messages", []))
    except Exception:
        n_msgs = -1

    print("[agent_node] invoke", {"user_id": _short(user_id), "n_msgs": n_msgs})

    # IMPORTANT: include system prompt each run, but don't store it in Mongo
    msgs = [SystemMessage(content=system_prompt)] + state["messages"]

    ai_msg = llm.invoke(msgs)

    tool_calls = bool(getattr(ai_msg, "tool_calls", None))
    print("[agent_node] llm_done", {"user_id": _short(user_id), "tool_calls": tool_calls})

    return {"messages": [ai_msg]}


def should_continue(state: State) -> str:
    last = state["messages"][-1]
    has_tools = bool(getattr(last, "tool_calls", None))
    print("[route] next", {"to": "tools" if has_tools else "end"})
    return "tools" if has_tools else END


builder = StateGraph(State)
builder.add_node("agent", agent_node)
builder.add_node("tools", ToolNode(TOOLS))
builder.add_edge(START, "agent")
builder.add_conditional_edges("agent", should_continue)
builder.add_edge("tools", "agent")

# Option A: No checkpointer. Mongo is your memory.
graph = builder.compile()


# ---- Mongo helpers ----
def save_message(thread_id: str, role: str, content: str, extra: Optional[dict] = None):
    msg = {"role": role, "content": content, "ts": _now()}
    if extra:
        msg["extra"] = extra

    try:
        threads_col.update_one(
            {"thread_id": thread_id},
            {
                "$setOnInsert": {"thread_id": thread_id, "created_at": _now()},
                "$push": {"messages": msg},
                "$set": {"updated_at": _now()},
            },
            upsert=True,
        )
    except Exception as e:
        print("[mongo] ERR_SAVE_MESSAGE", {"thread_id": _short(thread_id), "role": role, "err": repr(e)})
        raise


def load_last_messages(thread_id: str, limit: int = 20):
    try:
        doc = threads_col.find_one({"thread_id": thread_id}) or {}
    except Exception as e:
        print("[mongo] ERR_LOAD_THREAD", {"thread_id": _short(thread_id), "err": repr(e)})
        raise

    msgs = doc.get("messages", [])
    msgs = msgs[-limit:] if limit and len(msgs) > limit else msgs

    out = []
    for m in msgs:
        role = m.get("role")
        content = m.get("content", "")
        if role == "user":
            out.append(HumanMessage(content=content))
        elif role == "assistant":
            out.append(AIMessage(content=content))
        # skip tool messages for now
    return out


def serialize_new_messages(new_msgs: List[BaseMessage], thread_id: str):
    for m in new_msgs:
        try:
            if isinstance(m, HumanMessage):
                save_message(thread_id, "user", m.content)
            elif isinstance(m, AIMessage):
                save_message(thread_id, "assistant", m.content)
            elif isinstance(m, ToolMessage):
                extra = {"name": getattr(m, "name", None)}
                save_message(thread_id, "tool", m.content, extra=extra)
            else:
                print("[mongo] WARN_UNKNOWN_MESSAGE_TYPE", {"thread_id": _short(thread_id), "type": type(m).__name__})
        except Exception as e:
            print("[mongo] ERR_SERIALIZE_MESSAGE", {"thread_id": _short(thread_id), "type": type(m).__name__, "err": repr(e)})
            raise


# ---- Public function to call from any file ----
async def chat_turn(*, thread_id: str, text: str, user_id: Optional[str] = None, history_limit: int = 20) -> str:
    if user_id is None:
        user_id = thread_id

    trace_id = _mk_trace_id(thread_id)
    t0 = time.time()

    # Non-error entry log
    print("[chat_turn] start", {
        "trace": trace_id,
        "thread_id": _short(thread_id),
        "user_id": _short(user_id),
        "in_chars": len(text or ""),
        "history_limit": history_limit,
    })

    try:
        # 1) persist user msg
        save_message(thread_id, "user", text)
        print("[chat_turn] saved_user", {"trace": trace_id})

        # 2) load context
        history = load_last_messages(thread_id, limit=history_limit)
        print("[chat_turn] history", {"trace": trace_id, "n": len(history)})

        # 3) run agent
        print("[chat_turn] graph_start", {"trace": trace_id})
        out = await graph.ainvoke(
            {"id": user_id, "messages": history},
            config={"configurable": {"thread_id": thread_id}},
        )
        print("[chat_turn] graph_done", {"trace": trace_id})

        # 4) persist new messages created during this run
        out_msgs = out["messages"]
        new_msgs = out_msgs[len(history):]
        serialize_new_messages(new_msgs, thread_id)
        print("[chat_turn] saved_new", {"trace": trace_id, "n_new": len(new_msgs)})

        final_text = out_msgs[-1].content
        elapsed_ms = int((time.time() - t0) * 1000)

        print("[chat_turn] done", {"trace": trace_id, "out_chars": len(final_text or ""), "ms": elapsed_ms})
        return final_text

    except Exception as e:
        elapsed_ms = int((time.time() - t0) * 1000)
        print("[chat_turn] ERROR", {
            "trace": trace_id,
            "thread_id": _short(thread_id),
            "user_id": _short(user_id),
            "ms": elapsed_ms,
            "err": repr(e),
        })
        traceback.print_exc()

        # Optional: persist the error to Mongo for debugging
        # save_message(thread_id, "error", repr(e), extra={"traceback": traceback.format_exc(), "trace": trace_id})

        return "Sorry — something went wrong while processing your request."
