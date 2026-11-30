"""Read-only Vest inspection.

Static token:

    VEST_USER_TOKEN=... VEST_ACCOUNT_ID=... python -m connectors.vest.examples.read_only

Bridge mode (load connectors/vest/bridge.user.js in the Vest tab first):

    VEST_ACCOUNT_ID=... python -m connectors.vest.examples.read_only --bridge
"""
from __future__ import annotations

import argparse
import asyncio
import os
import time

from connectors.vest import VestClient, VestConfig
from connectors.vest.bridge import TokenBridge


def wait_for_token(bridge: TokenBridge, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while not bridge.has_token():
        if time.monotonic() >= deadline:
            raise SystemExit("no token arrived; open the Vest tab with the userscript loaded")
        time.sleep(0.5)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge", type=int, metavar="PORT", help="start the token bridge")
    args = parser.parse_args()

    bridge = None
    if args.bridge:
        bridge = TokenBridge(port=args.bridge).start()
        print(f"bridge port: {bridge.port}")
        print(f"bridge key:  {bridge.key}")
        print("paste both into connectors/vest/bridge.user.js, then open the Vest tab")
        wait_for_token(bridge)
        config = VestConfig(account_id=os.environ.get("VEST_ACCOUNT_ID") or None)
        tokens = bridge
    else:
        token = os.environ.get("VEST_USER_TOKEN", "")
        if not token:
            raise SystemExit("VEST_USER_TOKEN is required unless --bridge is used")
        config = VestConfig(token, os.environ.get("VEST_ACCOUNT_ID") or None)
        tokens = None

    try:
        async with VestClient(config, tokens=tokens) as client:
            accounts = await client.get_accounts()
            print(f"accounts: {len(accounts)}")
            for account in accounts:
                print(" ", account.get("account_id"), account.get("account_type"))
            if config.account_id:
                page = await client.get_positions()
                print(f"positions: {len(page['positions'])} of {page.get('total')}")
                for position in page["positions"]:
                    print(
                        " ",
                        position.get("symbol"),
                        position.get("side"),
                        position.get("quantity"),
                        position.get("openPrice"),
                    )
            orders = await client.get_open_orders()
            print(f"resting orders: {len(orders)}")
            info = await client.get_exchange_info()
            print(f"markets: {len(info['symbols'])}")
    finally:
        if bridge is not None:
            bridge.stop()


if __name__ == "__main__":
    asyncio.run(main())
