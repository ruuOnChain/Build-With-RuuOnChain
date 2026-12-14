"""Proof that a human is at the keyboard.

Approving, resuming and promoting are human actions. An agent with shell access
could type those commands too, so they can be locked behind a passphrase that is
read from the terminal and never from an argument or an environment variable.

This stops an agent from approving its own orders through the CLI or the
dashboard. It does not stop a process that runs as the same OS user and edits
the desk's files or reads the broker keys. For that, run the desk under its own
user or in a container. docs/security.md has the threat model.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os

from .state import DeskState

KEY, FAILS = "operator_passphrase", "operator_failures"
N, R, P = 2**14, 8, 1
MAX_FAILS, LOCK_SECONDS = 5, 60


class OperatorError(PermissionError):
    pass


def _hash(passphrase: str, salt: bytes) -> str:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=N, r=R, p=P).hex()


def is_set(state: DeskState) -> bool:
    return state.get(KEY) is not None


def set_passphrase(state: DeskState, new: str, old: str | None = None) -> None:
    if is_set(state):
        verify(state, old or "")
    if len(new) < 8:
        raise OperatorError("use at least 8 characters")
    salt = os.urandom(16)
    state.put(KEY, json.dumps({"salt": salt.hex(), "hash": _hash(new, salt)}))


def verify(state: DeskState, passphrase: str) -> None:
    raw = state.get(KEY)
    if raw is None:
        raise OperatorError("no operator passphrase yet, run: quantdesk operator set")
    fails = json.loads(state.get(FAILS) or '{"n": 0, "at": 0}')
    if fails["n"] >= MAX_FAILS and state.clock() - fails["at"] < LOCK_SECONDS:
        raise OperatorError(f"too many wrong passphrases, wait {LOCK_SECONDS} seconds")
    rec = json.loads(raw)
    if not hmac.compare_digest(_hash(passphrase, bytes.fromhex(rec["salt"])), rec["hash"]):
        state.put(FAILS, json.dumps({"n": fails["n"] + 1, "at": state.clock()}))
        raise OperatorError("wrong operator passphrase")
    state.put(FAILS, '{"n": 0, "at": 0}')


def needs_passphrase(state: DeskState, mode: str, broker_kind: str) -> bool:
    """auto: always once one is set, and always when the broker is not the simulator."""
    return mode == "always" or is_set(state) or (mode == "auto" and broker_kind != "paper")
