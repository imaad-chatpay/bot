from pymongo import MongoClient
from pymongo.errors import PyMongoError
import os
from dotenv import load_dotenv

load_dotenv()

# -------------------- Mongo Setup --------------------
MONGO_URI = os.getenv("MONGODB_URI")

print(f"[mongo] boot has_uri={bool(MONGO_URI)}")

try:
    client = MongoClient(MONGO_URI)  # connect is lazy; ping forces a real check
    client.admin.command("ping")
    print("[mongo] connected ping=ok")
except Exception as e:
    print(f"[mongo] ERR_CONNECT err={repr(e)} uri_present={bool(MONGO_URI)}")
    raise

db = client["UH_users"]
users = db["users"]

print("[mongo] using db=UH_users collection=users")


# -------------------- Helpers --------------------
def check_wallet_by_id(id: str) -> dict:
    """Check wallet for an id."""
    # entry log (keep it short)
    short_id = (id[:6] + "...") if isinstance(id, str) and len(id) > 6 else id
    print(f"[mongo] check_wallet_by_id start id={short_id}")

    try:
        record = users.find_one({"id": id})
    except PyMongoError as e:
        print(f"[mongo] ERR_FIND_ONE id={short_id} err={repr(e)}")
        return {"error": "Database error while checking wallet"}

    if not record:
        print(f"[mongo] check_wallet_by_id miss id={short_id}")
        return {"error": "No wallet associated with this id"}

    has_address = "address" in record
    has_wallet_id = "wallet_id" in record

    if has_address and has_wallet_id:
        print(f"[mongo] check_wallet_by_id hit id={short_id}")
        return {
            "wallet_id": record["wallet_id"],  # Privy wallet_id
            "address": record["address"],      # Solana address
        }

    # record exists but schema incomplete
    print(f"[mongo] check_wallet_by_id incomplete id={short_id} has_address={has_address} has_wallet_id={has_wallet_id}")
    return {"error": "No wallet associated with this id"}


def get_vector_db():
    # non-error trace
    print("[mongo] get_vector_db -> db=ChatPay")
    return client["ChatPay"]
