"""Blockchain access with web3.py.

Every robot signs its OWN transactions with its own private key (derived from Hardhat's
public test mnemonic, account #i). The contract sees msg.sender = that robot, which is
what makes each audit record attributable and non-repudiable.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from eth_account import Account
from web3 import Web3

Account.enable_unaudited_hdwallet_features()
HARDHAT_MNEMONIC = "test test test test test test test test test test test junk"  # public, test-only

DEFAULT_GAS = {
    "logDecision": 200_000,
    "submitUpdate": 300_000,
    "recordVerification": 200_000,
    "publishGlobal": 300_000,
    "anchorDecisionBatch": 300_000,
    "deactivateRobot": 100_000,
}


def account_for(index: int):
    return Account.from_mnemonic(HARDHAT_MNEMONIC, account_path=f"m/44'/60'/0'/0/{index}")


def load_deployment(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{p} not found: deploy the contract first (scripts/start_all.sh)")
    return json.loads(p.read_text())


class Chain:
    """One web3 connection + contract handle. Create one per thread that sends transactions."""

    def __init__(self, deployment: dict, rpc_url: str | None = None):
        self.deployment = deployment
        self.w3 = Web3(Web3.HTTPProvider(rpc_url or deployment["rpcUrl"], request_kwargs={"timeout": 30}))
        if not self.w3.is_connected():
            raise ConnectionError(f"cannot reach Ethereum node at {deployment['rpcUrl']}")
        self.chain_id = self.w3.eth.chain_id
        self.contract = self.w3.eth.contract(address=deployment["address"], abi=deployment["abi"])
        self.gas_price = self.w3.eth.gas_price
        self._nonces: dict[str, int] = {}
        self._lock = threading.Lock()

    def _next_nonce(self, address: str) -> int:
        with self._lock:
            if address not in self._nonces:
                self._nonces[address] = self.w3.eth.get_transaction_count(address, "pending")
            n = self._nonces[address]
            self._nonces[address] = n + 1
            return n

    def reset_nonce(self, address: str) -> None:
        with self._lock:
            self._nonces.pop(address, None)

    def send(self, account, fn_name: str, *args, wait: bool = True):
        fn = getattr(self.contract.functions, fn_name)(*args)
        tx = fn.build_transaction({
            "from": account.address,
            "nonce": self._next_nonce(account.address),
            "gas": DEFAULT_GAS.get(fn_name, 500_000),
            "gasPrice": self.gas_price,
            "chainId": self.chain_id,
        })
        signed = account.sign_transaction(tx)
        try:
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        except Exception:
            self.reset_nonce(account.address)
            raise
        if not wait:
            return tx_hash
        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        if receipt.status != 1:
            raise RuntimeError(f"{fn_name} reverted (tx {tx_hash.hex()})")
        return receipt

    # ---- reads
    def call(self, fn_name: str, *args):
        return getattr(self.contract.functions, fn_name)(*args).call()

    def events(self, name: str, from_block: int | None = None, **filters):
        ev = getattr(self.contract.events, name)
        return ev.get_logs(from_block=from_block if from_block is not None else self.deployment["deployBlock"],
                           argument_filters=filters or None)


@dataclass
class LoggerStats:
    sent: int = 0
    failed: int = 0
    gas_used: dict = field(default_factory=dict)  # fn_name -> [gasUsed, ...]


class AsyncAuditLogger:
    """Sends a robot's audit transactions from a background thread.

    The robot's control loop never waits for the blockchain: it enqueues the record and
    moves on (on a real network a block takes ~12 s; a robot cannot freeze that long).
    Failed sends are retried; flush() blocks until the queue is drained.
    """

    def __init__(self, deployment: dict, account, retries: int = 3):
        self.account = account
        self.retries = retries
        self.q: queue.Queue = queue.Queue()
        self.stats = LoggerStats()
        self._chain = Chain(deployment)  # own connection for this thread
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def submit(self, fn_name: str, *args, on_receipt=None) -> None:
        self.q.put((fn_name, args, on_receipt))

    def _run(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                self.q.task_done()
                return
            fn_name, args, cb = item
            for attempt in range(self.retries):
                try:
                    receipt = self._chain.send(self.account, fn_name, *args)
                    self.stats.sent += 1
                    self.stats.gas_used.setdefault(fn_name, []).append(receipt.gasUsed)
                    if cb:
                        cb(receipt)
                    break
                except Exception as e:  # noqa: BLE001 (retry anything; count final failure)
                    if attempt == self.retries - 1:
                        self.stats.failed += 1
                        print(f"[logger {self.account.address[:8]}] {fn_name} failed: {e}")
                    else:
                        time.sleep(0.2 * (attempt + 1))
            self.q.task_done()

    def flush(self) -> None:
        self.q.join()

    def close(self) -> None:
        self.flush()
        self.q.put(None)
        self._t.join(timeout=5)
