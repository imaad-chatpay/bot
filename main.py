import os
from dotenv import load_dotenv
import asyncio
import httpx
import redis
import json
import time
from simplebot import chat_turn

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
REDIS_HOST = os.getenv("REDIS_HOST")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0, decode_responses=True)

TELEGRAM_SEND_URL = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"


async def send_telegram_message(chat_id: int, text: str, worker_id: str, trace_id: str):
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                TELEGRAM_SEND_URL,
                json={"chat_id": chat_id, "text": text},
            )
            if resp.status_code >= 400:
                print(f"[worker {worker_id}] ERR_TELEGRAM_HTTP trace_id={trace_id} chat_id={chat_id} "
                      f"status={resp.status_code} body={resp.text[:200]}")
    except Exception as e:
        print(f"[worker {worker_id}] ERR_SEND_TELEGRAM trace_id={trace_id} chat_id={chat_id} err={repr(e)}")
        raise


async def main():
    WORKER_ID = os.getenv("WORKER_ID", "1")

    print(f"[worker {WORKER_ID}] boot redis={REDIS_HOST}:{REDIS_PORT} bot_token={bool(BOT_TOKEN)}")
    print(f"[worker {WORKER_ID}] listening on chatpay_queue...")

    last_idle_log = time.time()

    try:
        while True:
            # ---- Redis pop (error + optional idle log) ----
            try:
                task = r.blpop("chatpay_queue", timeout=1)
            except Exception as e:
                print(f"[worker {WORKER_ID}] ERR_REDIS_BLPOP err={repr(e)}")
                await asyncio.sleep(1)
                continue

            if not task:
                # rate-limited idle log (every ~60s)
                now = time.time()
                if now - last_idle_log > 60:
                    print(f"[worker {WORKER_ID}] idle (no tasks)")
                    last_idle_log = now
                continue

            _, task = task  # raw JSON string
            print(f"[worker {WORKER_ID}] dequeued bytes={len(task)}")

            # ---- JSON parse ----
            try:
                data = json.loads(task)
            except Exception as e:
                print(f"[worker {WORKER_ID}] ERR_JSON_LOADS err={repr(e)} raw={task[:200]}")
                continue

            # ---- Telegram update parsing ----
            message = data.get("message", {}) or {}
            if not message:
                # Optional: uncomment if you want visibility into non-message updates
                # print(f"[worker {WORKER_ID}] skip reason=no_message update_id={data.get('update_id')}")
                continue

            sender = message.get("from", {}) or {}
            chat = message.get("chat", {}) or {}

            user_id_val = sender.get("id") or chat.get("id")
            chat_id = chat.get("id")
            user_text = (message.get("text") or "").strip()

            trace_id = str(message.get("message_id") or data.get("update_id") or "no-trace")

            if user_id_val is None or chat_id is None or not user_text:
                # Optional: uncomment for debugging skip reasons
                # print(f"[worker {WORKER_ID}] skip trace_id={trace_id} user_id_val={user_id_val} chat_id={chat_id} text_len={len(user_text)}")
                continue

            user_id = str(user_id_val)

            # ---- Non-error meta logs (high signal) ----
            print(f"[worker {WORKER_ID}] msg trace_id={trace_id} update_id={data.get('update_id')} "
                  f"chat_id={chat_id} user_id={user_id} msg_id={message.get('message_id')}")
            print(f"[worker {WORKER_ID}] in_chars trace_id={trace_id} n={len(user_text)}")

            # ---- AI call ----
            try:
                print(f"[worker {WORKER_ID}] ai_start trace_id={trace_id} thread_id={user_id}")
                ai_response = await chat_turn(thread_id=user_id, text=user_text)
                print(f"[worker {WORKER_ID}] ai_done trace_id={trace_id} out_chars={len(ai_response or '')}")
            except Exception as e:
                print(f"[worker {WORKER_ID}] ERR_CHAT_TURN trace_id={trace_id} user_id={user_id} err={repr(e)}")
                continue

            # ---- Telegram send ----
            try:
                await send_telegram_message(chat_id, ai_response, WORKER_ID, trace_id)
                print(f"[worker {WORKER_ID}] sent trace_id={trace_id} chat_id={chat_id}")
                print(f"[worker {WORKER_ID}] ✅ replied trace_id={trace_id} user_id={user_id}")
            except Exception as e:
                # send_telegram_message already logged details; keep this as a final guard
                print(f"[worker {WORKER_ID}] ERR_SEND_WRAPPER trace_id={trace_id} err={repr(e)}")
                continue

    finally:
        print(f"[worker {WORKER_ID}] shutdown")


if __name__ == "__main__":
    asyncio.run(main())
