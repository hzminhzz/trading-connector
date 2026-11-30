"""Sanctioned paths per stage for this repo.

The atlas renders ``AUTHORITY`` as section 1, so this table is what a new agent
reads before choosing a module or command. One row per stage, and no row without
the document that governs it.

Rules for changing this file:

* ``command`` is the executable path an operator or agent runs, not prose. Where a
  repo exposes a library rather than a CLI, name the module and the entry symbol.
* ``verified`` means this row was exercised against the current tree (its paths
  exist and its test names it), not that it was convenient to assert.
* Anything that looks like it advances the same stage but is not listed here is
  out of scope. Provider drafts under ``connectors/<provider>/`` that the
  disposition doc parks are drafts, never gates.
"""

from __future__ import annotations

from typing import TypedDict


class Row(TypedDict):
    stage: str
    command: str
    module: str
    doc: str
    verified: bool


AUTHORITY: tuple[Row, ...] = (
    {
        "stage": "Propr REST command transport",
        "command": "python -c 'from connectors.propr.sdk import ProprClient; ProprClient().health()'",
        "module": "connectors/propr/rest.py",
        "doc": "connectors/propr/OPERATOR_RUNBOOK.md",
        "verified": True,
    },
    {
        "stage": "Propr WebSocket state events",
        "command": "connectors.propr.ws (subscribe; state only, never commands)",
        "module": "connectors/propr/ws.py",
        "doc": "connectors/propr/TRANSPORT_HARDENING.md",
        "verified": True,
    },
    {
        "stage": "Propr read-only native evidence",
        "command": "connectors.propr.native_evidence:collect (propr_native_evidence_v1)",
        "module": "connectors/propr/native_evidence.py",
        "doc": "connectors/propr/NATIVE_EVIDENCE.md",
        "verified": True,
    },
    {
        "stage": "Propr order intent and execution",
        "command": "connectors.propr.execution / connectors.propr.ml4t_bridge:ProprLiveBroker",
        "module": "connectors/propr/execution.py",
        "doc": "connectors/propr/COMPATIBILITY.md",
        "verified": True,
    },
    {
        "stage": "Shadow intent evaluation",
        "command": "connectors.propr.shadow:ML4TShadowBroker",
        "module": "connectors/propr/shadow.py",
        "doc": "connectors/propr/PLAN.md",
        "verified": True,
    },
    {
        "stage": "Bybit Demo account and feed",
        "command": "connectors.bybit.broker (BYBIT_MODE=read_only, dedicated Demo credentials)",
        "module": "connectors/bybit/broker.py",
        "doc": "docs/PROVIDER-DRAFT-DISPOSITION-20261107.md",
        "verified": True,
    },
    {
        "stage": "Hyperliquid account and feed",
        "command": "connectors.hyperliquid.broker",
        "module": "connectors/hyperliquid/broker.py",
        "doc": "docs/architecture.md",
        "verified": True,
    },
    {
        "stage": "MyFundedPerps draft transport (tracked, not accepted)",
        "command": "connectors.myfundedperpetuals.account_stream / market_stream",
        "module": "connectors/myfundedperpetuals/account_stream.py",
        "doc": "docs/PROVIDER-DRAFT-DISPOSITION-20261107.md",
        "verified": True,
    },
    {
        "stage": "Vanta draft transport (tracked, not accepted)",
        "command": "connectors.vanta.client (HMAC signing, account-bound reads)",
        "module": "connectors/vanta/client.py",
        "doc": "connectors/vanta/PLAN.md",
        "verified": True,
    },
    {
        "stage": "Vest draft transport (tracked, not accepted; read-only session API)",
        "command": "connectors.vest.client",
        "module": "connectors/vest/client.py",
        "doc": "connectors/vest/PLAN.md",
        "verified": True,
    },
    {
        "stage": "Verification 1 — unit tests (synthetic responses, mock clients)",
        "command": "pytest connectors/propr/tests",
        "module": "connectors/propr/tests",
        "doc": "AGENTS.md",
        "verified": True,
    },
    {
        "stage": "Verification 2 — protocol conformance",
        "command": "pytest connectors/propr/tests -k protocol",
        "module": "connectors/propr/tests",
        "doc": "AGENTS.md",
        "verified": True,
    },
)
