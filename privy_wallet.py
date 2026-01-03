import os
from privy import PrivyAPI
from dotenv import load_dotenv
from solana.rpc.api import Client
from solders.pubkey import Pubkey
from spl.token.instructions import (
    get_associated_token_address,
    create_associated_token_account,
    transfer,
    TransferParams,
)
import base64
import requests
from requests.exceptions import RequestException
from solders.message import MessageV0
from solders.transaction import VersionedTransaction
from solders.null_signer import NullSigner
from db import users
from spl.token.constants import TOKEN_PROGRAM_ID

load_dotenv()

MAINNET_RPC_URL = os.getenv("MAINNET_RPC_URL")
PRIVY_SECRET = os.getenv("PRIVY_SECRET")
PRIVY_ID = os.getenv("PRIVY_ID")
PRIVY_WALLET_URL = os.getenv("PRIVY_WALLET_URL")
MINT_ADDRESS = os.getenv("USDC_MINT_ADDRESS")
PAYER_ADDRESS = os.getenv("PAYER_ADDRESS")
WALLET_ID = os.getenv("WALLET_ID")

def _short(x: str | None, n: int = 6) -> str:
    if not x:
        return "None"
    x = str(x)
    return (x[:n] + "...") if len(x) > n else x

print("[pay] boot", {
    "has_rpc": bool(MAINNET_RPC_URL),
    "has_privy": bool(PRIVY_ID and PRIVY_SECRET),
    "has_wallet_url": bool(PRIVY_WALLET_URL),
    "has_mint": bool(MINT_ADDRESS),
    "has_payer": bool(PAYER_ADDRESS),
    "has_wallet_id": bool(WALLET_ID),
})

client = PrivyAPI(app_id=PRIVY_ID, app_secret=PRIVY_SECRET)


def privy_sign_and_send_sponsored(wallet_id: str, base64_tx: str):
    """
    Sends a base64-encoded Solana transaction to Privy for sign+send with sponsorship enabled.
    Logs status code and short error snippets; never logs secrets or full tx.
    """
    auth = base64.b64encode(f"{PRIVY_ID}:{PRIVY_SECRET}".encode()).decode()

    print("[pay] privy_send start", {
        "wallet_id": _short(wallet_id),
        "tx_b64_len": len(base64_tx or ""),
    })

    try:
        resp = requests.post(
            f"https://api.privy.io/v1/wallets/{wallet_id}/rpc",
            headers={
                "Authorization": f"Basic {auth}",
                "Content-Type": "application/json",
                "privy-app-id": PRIVY_ID,
            },
            json={
                "method": "signAndSendTransaction",
                "caip2": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",  # mainnet
                "sponsor": True,
                "params": {"transaction": base64_tx, "encoding": "base64"},
            },
            timeout=30,
        )
    except RequestException as e:
        print("[pay] ERR_PRIVY_HTTP", {"wallet_id": _short(wallet_id), "err": repr(e)})
        raise

    if resp.status_code >= 400:
        print("[pay] ERR_PRIVY_STATUS", {
            "wallet_id": _short(wallet_id),
            "status": resp.status_code,
            "body": resp.text[:250],
        })
    else:
        # don't print full body; just a small hint that it succeeded
        print("[pay] privy_send ok", {"wallet_id": _short(wallet_id), "status": resp.status_code})

    return resp


def check_ata(owner_address: str, mint_address: str, rpc_url: str = MAINNET_RPC_URL) -> dict:
    """
    Checks whether the associated token account exists for (owner, mint).
    """
    owner = Pubkey.from_string(owner_address)
    mint = Pubkey.from_string(mint_address)
    ata = get_associated_token_address(owner, mint)

    try:
        rpc = Client(rpc_url)
        info = rpc.get_account_info(ata)
        exists = info.value is not None
        print("[pay] ata_check", {"owner": _short(owner_address), "ata": _short(str(ata)), "exists": exists})
        return {
            "ata": str(ata),
            "exists": exists,
            "owner_program": str(info.value.owner) if info.value else None,
        }
    except Exception as e:
        print("[pay] ERR_ATA_CHECK", {
            "owner": _short(owner_address),
            "mint": _short(mint_address),
            "ata": _short(str(ata)),
            "err": repr(e),
        })
        raise


def build_create_ata_tx_base64(
    payer_address: str,   # pays fees (Privy will sign this)
    owner_address: str,   # who will own the ATA
    mint_address: str,    # token mint (e.g., USDC)
    rpc_url: str = MAINNET_RPC_URL,
) -> dict:
    """
    Builds a create-ATA transaction (base64) if ATA doesn't exist.
    """
    payer = Pubkey.from_string(payer_address)
    owner = Pubkey.from_string(owner_address)
    mint = Pubkey.from_string(mint_address)
    ata = get_associated_token_address(owner, mint)

    try:
        rpc = Client(rpc_url)
        if rpc.get_account_info(ata).value is not None:
            print("[pay] ata_create skip_exists", {"owner": _short(owner_address), "ata": _short(str(ata))})
            return {"ata": str(ata), "already_exists": True, "transaction": None}
    except Exception as e:
        print("[pay] ERR_ATA_EXISTS_CHECK", {"owner": _short(owner_address), "ata": _short(str(ata)), "err": repr(e)})
        raise

    try:
        ix = create_associated_token_account(payer=payer, owner=owner, mint=mint)
        recent_blockhash = rpc.get_latest_blockhash().value.blockhash
    except Exception as e:
        print("[pay] ERR_BLOCKHASH_OR_IX", {"payer": _short(payer_address), "owner": _short(owner_address), "err": repr(e)})
        raise

    try:
        msg = MessageV0.try_compile(
            payer=payer,
            instructions=[ix],
            address_lookup_table_accounts=[],
            recent_blockhash=recent_blockhash,
        )
        tx = VersionedTransaction(msg, [NullSigner(payer)])  # Privy signs payer
        tx_b64 = base64.b64encode(bytes(tx)).decode("utf-8")
        print("[pay] ata_create built", {"owner": _short(owner_address), "ata": _short(str(ata)), "tx_b64_len": len(tx_b64)})
        return {"ata": str(ata), "already_exists": False, "transaction": tx_b64}
    except Exception as e:
        print("[pay] ERR_BUILD_ATA_TX", {"payer": _short(payer_address), "owner": _short(owner_address), "err": repr(e)})
        raise


def create_privy_wallet(id: str):
    """
    Generate a new non-custodial Solana wallet using Privy if the user doesn't already have one.
    Stores wallet_id + address in Mongo.
    """
    short_id = _short(id)

    print("[pay] create_wallet start", {"id": short_id})

    # DB check
    try:
        record = users.find_one({"id": id})
    except Exception as e:
        print("[pay] ERR_DB_FIND_USER", {"id": short_id, "err": repr(e)})
        raise

    if record and "address" in record and "wallet_id" in record:
        print("[pay] create_wallet already_exists", {"id": short_id, "address": _short(record.get("address"))})
        return "User already has a wallet " + record["address"]

    auth_string = f"{PRIVY_ID}:{PRIVY_SECRET}"
    encoded_auth = base64.b64encode(auth_string.encode()).decode()

    payload = {"chain_type": "solana"}
    headers = {
        "privy-app-id": PRIVY_ID,
        "Authorization": f"Basic {encoded_auth}",
        "Content-Type": "application/json",
    }

    # Privy wallet create
    try:
        response = requests.post(PRIVY_WALLET_URL, json=payload, headers=headers, timeout=30)
    except RequestException as e:
        print("[pay] ERR_PRIVY_CREATE_HTTP", {"id": short_id, "err": repr(e)})
        raise

    if response.status_code >= 400:
        print("[pay] ERR_PRIVY_CREATE_STATUS", {"id": short_id, "status": response.status_code, "body": response.text[:250]})
        raise RuntimeError("Privy wallet creation failed")

    response_json = response.json()
    print("[pay] create_wallet privy_ok", {"id": short_id, "address": _short(response_json.get("address")), "wallet_id": _short(response_json.get("id"))})

    # Create USDC ATA for new wallet (sponsored via configured WALLET_ID payer)
    try:
        res = build_create_ata_tx_base64(
            payer_address=PAYER_ADDRESS,
            owner_address=response_json["address"],
            mint_address=MINT_ADDRESS,
        )
        print("[pay] create_wallet ata_status", {"already_exists": res["already_exists"], "ata": _short(res["ata"])})
    except Exception as e:
        print("[pay] ERR_CREATE_WALLET_ATA_BUILD", {"id": short_id, "err": repr(e)})
        raise

    if not res["already_exists"] and res["transaction"]:
        try:
            resp = privy_sign_and_send_sponsored(WALLET_ID, res["transaction"])
            # keep only a small snippet
            print("[pay] create_wallet ata_sent", {"status": resp.status_code, "body": resp.text[:200]})
        except Exception as e:
            print("[pay] ERR_CREATE_WALLET_ATA_SEND", {"id": short_id, "err": repr(e)})
            raise

    # Insert DB record
    try:
        users.insert_one(
            {
                "id": id,
                "address": response_json["address"],
                "wallet_id": response_json["id"],
            }
        )
        print("[pay] create_wallet db_insert_ok", {"id": short_id})
    except Exception as e:
        print("[pay] ERR_DB_INSERT_USER", {"id": short_id, "err": repr(e)})
        raise

    return response_json["address"]


def create_spl_transfer_transaction(
    from_address: str,
    to_address: str,
    token_mint_address: str,
    amount: float,
    decimals: int,
    rpc_url: str = MAINNET_RPC_URL,
) -> dict:
    """
    Builds a SPL token transfer transaction as base64 (unsigned by Privy wallet).
    """
    from_pubkey = Pubkey.from_string(from_address)
    to_pubkey = Pubkey.from_string(to_address)
    mint_pubkey = Pubkey.from_string(token_mint_address)

    from_token_account = get_associated_token_address(from_pubkey, mint_pubkey)
    to_token_account = get_associated_token_address(to_pubkey, mint_pubkey)

    token_amount = int(amount * (10**decimals))
    print("[pay] transfer_build", {
        "from": _short(from_address),
        "to": _short(to_address),
        "amount": amount,
        "token_amount": token_amount,
        "decimals": decimals,
        "from_ata": _short(str(from_token_account)),
        "to_ata": _short(str(to_token_account)),
    })

    try:
        rpc = Client(rpc_url)

        ix = transfer(
            TransferParams(
                program_id=TOKEN_PROGRAM_ID,
                source=from_token_account,
                dest=to_token_account,
                owner=from_pubkey,
                amount=token_amount,
                signers=[],
            )
        )

        recent_blockhash = rpc.get_latest_blockhash().value.blockhash

        msg = MessageV0.try_compile(
            payer=from_pubkey,
            instructions=[ix],
            address_lookup_table_accounts=[],
            recent_blockhash=recent_blockhash,
        )

        tx = VersionedTransaction(msg, [NullSigner(from_pubkey)])  # Privy will sign
        serialized_tx = base64.b64encode(bytes(tx)).decode("utf-8")
        print("[pay] transfer_tx_built", {"tx_b64_len": len(serialized_tx)})
        return {"transaction": serialized_tx}
    except Exception as e:
        print("[pay] ERR_BUILD_TRANSFER_TX", {"err": repr(e)})
        raise


def make_usdc_payment(id: str, to_address: str, amount: float):
    """
    Send USDC on Solana using a Privy wallet.

    Logs:
    - DB lookup
    - ATA checks / creations
    - transfer build
    - Privy send status
    """
    short_id = _short(id)
    print("[pay] usdc_payment start", {"id": short_id, "to": _short(to_address), "amount": amount})

    # DB lookup
    try:
        record = users.find_one({"id": id})
    except Exception as e:
        print("[pay] ERR_DB_FIND_USER", {"id": short_id, "err": repr(e)})
        raise

    if not record or "wallet_id" not in record or "address" not in record:
        print("[pay] usdc_payment no_wallet", {"id": short_id})
        return {"error": "No wallet associated with this id"}

    wallet_id = record["wallet_id"]
    from_address = record["address"]
    rpc_url = MAINNET_RPC_URL

    USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

    print("[pay] usdc_payment meta", {"from": _short(from_address), "wallet_id": _short(wallet_id)})

    # ATA checks
    try:
        from_ata = check_ata(owner_address=from_address, mint_address=USDC_MINT, rpc_url=rpc_url)
        to_ata = check_ata(owner_address=to_address, mint_address=USDC_MINT, rpc_url=rpc_url)
        print("[pay] usdc_payment ata", {"from_exists": from_ata["exists"], "to_exists": to_ata["exists"]})
    except Exception as e:
        print("[pay] ERR_ATA_STAGE", {"id": short_id, "err": repr(e)})
        raise

    # Create sender ATA if missing
    if not from_ata["exists"]:
        print("[pay] usdc_payment create_from_ata", {"from": _short(from_address)})
        try:
            res = build_create_ata_tx_base64(
                payer_address=from_address,
                owner_address=from_address,
                mint_address=USDC_MINT,
                rpc_url=rpc_url,
            )
            if res["transaction"]:
                privy_sign_and_send_sponsored(wallet_id, res["transaction"])
        except Exception as e:
            print("[pay] ERR_CREATE_FROM_ATA", {"id": short_id, "err": repr(e)})
            raise

    # Create recipient ATA if missing
    if not to_ata["exists"]:
        print("[pay] usdc_payment create_to_ata", {"to": _short(to_address)})
        try:
            res = build_create_ata_tx_base64(
                payer_address=from_address,  # sponsor/sender pays
                owner_address=to_address,
                mint_address=USDC_MINT,
                rpc_url=rpc_url,
            )
            if res["transaction"]:
                privy_sign_and_send_sponsored(wallet_id, res["transaction"])
        except Exception as e:
            print("[pay] ERR_CREATE_TO_ATA", {"id": short_id, "err": repr(e)})
            raise

    # Build transfer tx
    try:
        tx = create_spl_transfer_transaction(
            from_address=from_address,
            to_address=to_address,
            token_mint_address=USDC_MINT,
            amount=amount,
            decimals=6,
            rpc_url=rpc_url,
        )
    except Exception as e:
        print("[pay] ERR_TRANSFER_BUILD", {"id": short_id, "err": repr(e)})
        raise

    # Privy send transfer
    try:
        resp = privy_sign_and_send_sponsored(wallet_id, tx["transaction"])
        out = resp.json()
        # Avoid dumping everything; print small hint for correlation
        print("[pay] usdc_payment sent", {"status": resp.status_code})
        return out
    except Exception as e:
        print("[pay] ERR_TRANSFER_SEND", {"id": short_id, "err": repr(e)})
        raise


"""
# Example run:
print(make_usdc_payment(
    id="785862166",
    to_address="6T6VVAda3mQ65cW8g64YvNLfm47VVWndekdR1dEA54fE",
    amount=0.1,
))
"""
