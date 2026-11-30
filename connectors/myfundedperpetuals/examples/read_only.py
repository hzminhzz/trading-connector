"""Read-only MyFundedPerps identity, risk completeness and market quote."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from connectors.myfundedperpetuals.client import MyFundedPerpetualsClient  # noqa: E402
from connectors.myfundedperpetuals.config import Environment, MyFundedPerpetualsConfig  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only MyFundedPerps account risk and market quote. Prints no secrets."
    )
    parser.add_argument("--environment", choices=["live", "test"], required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--api-key-env", default="FP_API_KEY")
    parser.add_argument("--market-id")
    return parser.parse_args(argv)


async def main(args: argparse.Namespace) -> None:
    key = os.environ.get(args.api_key_env)
    if not key:
        raise SystemExit(f"Missing API key in {args.api_key_env}")
    config = MyFundedPerpetualsConfig(
        Environment(args.environment), api_key=key, account_id=args.account_id
    )
    async with MyFundedPerpetualsClient(config) as client:
        account = await client.get_account()
        print(f"account={account.id} stage={account.stage} status={account.status}")
        risk = account.risk
        if risk is None:
            print("risk=absent")
        else:
            print(f"marks_complete={risk.marks_complete} missing_markets={len(risk.missing_markets)}")
            print(f"equity_known={risk.equity is not None} available_balance={risk.available_balance}")
            print(f"remaining_profit_equity={risk.remaining_profit_equity}")
        markets = await client.list_markets()
        print(f"markets={len(markets)}")
        if args.market_id:
            quote = await client.get_quote(args.market_id)
            print(f"quote={quote.market_id} bid={quote.bid} ask={quote.ask} mid={quote.mid}")
            print(f"fillable={quote.fillable} reason={quote.unfillable_reason}")


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
