import asyncio
import os
from simplebot import chat_turn

async def main():
    # Set it like: THREAD_ID=test-thread-2 python cli_chat.py
    thread_id = os.getenv("THREAD_ID", "test-thread-1")

    print(f"Thread: {thread_id}  (type 'exit' to quit)\n")

    while True:
        text = input("You: ").strip()
        if text.lower() == "exit":
            break

        reply = await chat_turn(thread_id=thread_id, text=text)
        print(f"Agent: {reply}")

if __name__ == "__main__":
    asyncio.run(main())
