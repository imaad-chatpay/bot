import os
from dotenv import load_dotenv
import asyncio
from solana.rpc.api import Client
from solders.pubkey import Pubkey
from solana.rpc.types import TokenAccountOpts
from spl.token.constants import TOKEN_PROGRAM_ID
from db import users
from typing import List
import time

load_dotenv()

MAINNET_RPC_URL = os.getenv("MAINNET_RPC_URL")


def _short(x: str | None, n: int = 6) -> str:
    if not x:
        return "None"
    x = str(x)
    return (x[:n] + "...") if len(x) > n else x


def explorer_tx_url(signature: str) -> str:
    return f"https://explorer.solana.com/tx/{signature}?cluster=mainnet-beta"


def fetch_token_balances(client: Client, owner: Pubkey) -> List[dict]:
    """Return a list of SPL-token balances in UI units."""
    opts = TokenAccountOpts(program_id=TOKEN_PROGRAM_ID, encoding="jsonParsed")
    resp = client.get_token_accounts_by_owner_json_parsed(owner, opts)

    tokens: List[dict] = []
    for acc in resp.value:
        info = acc.account.data.parsed["info"]
        mint = info["mint"]
        tkn_amt = info["tokenAmount"]
        ui_amt = tkn_amt.get("uiAmountString") or str(
            int(tkn_amt["amount"]) / 10 ** tkn_amt["decimals"]
        )
        tokens.append({"mint": mint, "uiAmount": ui_amt, "decimals": tkn_amt["decimals"]})
    return tokens


def lamports_to_sol(lamports: int) -> float:
    return lamports / 1_000_000_000


async def get_balance(id: str) -> dict:
    """Return wallet balances."""
    t0 = time.time()
    print("[wallet] get_balance start", {"id": _short(id)})

    # DB lookup
    try:
        record = users.find_one({"id": id})
    except Exception as e:
        print("[wallet] ERR_DB_FIND_USER", {"id": _short(id), "err": repr(e)})
        return {"success": False, "message": f"DB error: {e}"}

    if not (record and "address" in record and "wallet_id" in record):
        print("[wallet] get_balance no_wallet", {"id": _short(id)})
        return {"success": False, "message": "Invalid ID"}

    wallet_address = record["address"]
    print("[wallet] get_balance user", {"id": _short(id), "addr": _short(wallet_address)})

    try:
        client = Client(MAINNET_RPC_URL)
        public_key = Pubkey.from_string(wallet_address)
        print("[wallet] rpc_ready", {"addr": _short(str(public_key))})

        # SOL balance
        balance_resp = client.get_balance(public_key)
        balance = balance_resp.value if balance_resp and balance_resp.value else 0
        print("[wallet] sol_balance", {"lamports": balance, "sol": lamports_to_sol(balance)})

        # Token balances (soft-fail)
        tokens: List[dict] = []
        try:
            tokens = fetch_token_balances(client, public_key)
            print("[wallet] tokens_found", {"n": len(tokens)})
        except Exception as e:
            print("[wallet] WARN_TOKEN_FETCH", {"err": repr(e)})

        # Format
        token_lines = [f" • {t['uiAmount']} ({t['mint']})" for t in tokens]
        balance_lines = [f" • {lamports_to_sol(balance):.6f} SOL"]
        balances_text = "\n".join(balance_lines + token_lines)

        msg = (
            f"Address: {public_key}\n\n"
            f"Balances:\n{balances_text}\n\n"
        )

        elapsed_ms = int((time.time() - t0) * 1000)
        print("[wallet] get_balance done", {"ms": elapsed_ms})

        return {
            "success": True,
            "address": str(public_key),
            "balanceLamports": balance,
            "tokens": tokens,
            "message": msg,
        }

    except Exception as exc:
        elapsed_ms = int((time.time() - t0) * 1000)
        print("[wallet] ERR_GET_BALANCE", {
            "id": _short(id),
            "addr": _short(wallet_address),
            "ms": elapsed_ms,
            "err": repr(exc),
        })
        return {"success": False, "message": f"Error: {exc}"}


async def get_transactions(id: str) -> dict:
    """Return recent transactions."""
    t0 = time.time()
    print("[wallet] get_transactions start", {"id": _short(id)})

    # DB lookup
    try:
        record = users.find_one({"id": id})
    except Exception as e:
        print("[wallet] ERR_DB_FIND_USER", {"id": _short(id), "err": repr(e)})
        return {"success": False, "message": f"DB error: {e}"}

    if not (record and "address" in record and "wallet_id" in record):
        print("[wallet] get_transactions no_wallet", {"id": _short(id)})
        return {"success": False, "message": "Invalid ID"}

    wallet_address = record["address"]
    print("[wallet] get_transactions user", {"id": _short(id), "addr": _short(wallet_address)})

    try:
        client = Client(MAINNET_RPC_URL)
        public_key = Pubkey.from_string(wallet_address)
        print("[wallet] rpc_ready", {"addr": _short(str(public_key))})

        # Recent transactions (soft-fail)
        tx_links = []
        try:
            sigs = client.get_signatures_for_address(public_key, limit=5).value
            n = len(sigs) if sigs else 0
            print("[wallet] sigs_found", {"n": n})
            tx_links = [explorer_tx_url(s.signature) for s in sigs] if sigs else []
        except Exception as tx_err:
            print("[wallet] WARN_TX_FETCH", {"err": repr(tx_err)})

        tx_section = "\n".join(tx_links) if tx_links else "No recent transactions."

        msg = (
            f"Address: {public_key}\n\n"
            f"Recent TX:\n{tx_section}"
        )

        elapsed_ms = int((time.time() - t0) * 1000)
        print("[wallet] get_transactions done", {"ms": elapsed_ms})

        return {
            "success": True,
            "address": str(public_key),
            "transactions": tx_links,
            "message": msg,
        }

    except Exception as exc:
        elapsed_ms = int((time.time() - t0) * 1000)
        print("[wallet] ERR_GET_TRANSACTIONS", {
            "id": _short(id),
            "addr": _short(wallet_address),
            "ms": elapsed_ms,
            "err": repr(exc),
        })
        return {"success": False, "message": f"Error: {exc}"}


"""
if __name__ == "__main__":
    result = asyncio.run(get_balance("test-thread-1"))
    print(result)
"""
