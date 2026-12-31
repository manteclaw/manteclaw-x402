"""Agent-jobs funding_status_read_at + counts/as_of (Dec 31, 2026,
feature asks items 3+6), applied to all five rails.

Rail modules import the x402 SDK / httpx, which are not installed in
this environment, so helpers are extracted by AST and exec'd with a
stub namespace (same pattern as test_rail_medium_fixes). Source APIs
and chain RPC are faked; no network. Run:
python3 -m unittest tests.test_agent_jobs_funding_counts
"""
import ast
import asyncio
import pathlib
import time
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAILS = ["server-v5.py", "solana/server-solana.py",
         "xrpl/server-xrpl.py", "cardano/catalog_d.py",
         "polygon/catalog_d.py"]
FUNCS = ["_submission_state", "_job_flags", "_job_int",
         "_job_rpc_batch", "_verify_taskmarket_locks",
         "_verify_make_fun_locks", "_jobs_make_fun",
         "_jobs_taskmarket", "_jobs_surplus", "_agent_jobs_counts",
         "_agent_jobs_board", "premium_agent_jobs",
         "premium_agent_jobs_source"]
CONSTS = {"_JOB_RPC", "_JOB_SOLANA_RPC", "_JOB_TRANSFER_TOPIC",
          "_AGENT_JOBS_CACHE", "_AGENT_JOBS_TTL",
          "_AGENT_JOBS_SOURCES"}
TRANSFER_TOPIC = ("0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11"
                  "628f55a4df523b3ef")


def _fnum(x):
    try:
        return float(x)
    except Exception:
        return None


def _iso_from_epoch(ts):
    try:
        return datetime.fromtimestamp(float(ts),
                                      timezone.utc).isoformat()
    except Exception:
        return None


async def _fake_get_json(url, params=None):
    if "make.fun" in url:
        return {"items": [
            {"title": "verified contest", "potUsd": 10,
             "url": "/c/1", "deadline": "2999-01-01T00:00:00+00:00",
             "status": "open",
             "escrowLock": {"program_id": "Prog111",
                            "cluster": "mainnet-beta",
                            "escrow": "Escrow111",
                            "vault": "Vault111", "mint": "Mint111",
                            "held_base_units": 100,
                            "claimed_base_units": 0,
                            "open_tx": "tx1"}},
            {"title": "closed window", "potUsd": 5, "url": "/c/2",
             "deadline": "2999-01-01T00:00:00+00:00",
             "status": "open", "submissionWindowOpen": False},
        ]}
    if "taskmarket" in url:
        return {"tasks": [
            {"id": "0xabc", "status": "open",
             "description": "Escrowed task title here",
             "reward": "5000000", "escrowTxHash": "0xdead",
             "chainId": 8453,
             "expiryTime": "2999-01-01T00:00:00+00:00",
             "submissionCount": 1},
        ]}
    if "surplusllm" in url:
        return {"data": [
            {"id": 7, "status": "open", "accepting_entries": True,
             "title": "surplus task", "reward_usd": 3,
             "poster": "0xposter", "entries_close_at": 4102444800,
             "entry_count": 0},
        ]}
    raise AssertionError(url)


async def _fake_post_json(url, calls):
    method = calls[0]["method"]
    if method == "getMultipleAccounts":
        return [{"jsonrpc": "2.0", "id": 1, "result": {"value": [
            {"owner": "Prog111"},
            {"owner": "TokenProg", "data": {"parsed": {"info": {
                "mint": "Mint111", "owner": "Escrow111",
                "tokenAmount": {"amount": "100"}}}}},
        ]}}]
    if method == "eth_getTransactionReceipt":
        return [{"jsonrpc": "2.0", "id": c["id"], "result": {
            "status": "0x1", "blockNumber": "0x10",
            "logs": [
                {"address": "0xescrow", "topics": ["0xabc"],
                 "data": "0x0"},
                {"address": "0xtoken", "topics": [TRANSFER_TOPIC],
                 "data": hex(5000000)},
            ]}} for c in calls]
    raise AssertionError(method)


def extract(path):
    src = (ROOT / path).read_text()
    tree = ast.parse(src)
    ns = {"asyncio": asyncio, "time": time, "datetime": datetime,
          "timezone": timezone, "_fnum": _fnum,
          "_iso_from_epoch": _iso_from_epoch,
          "_get_json": _fake_get_json,
          "_post_json": _fake_post_json,
          "_safe_err": lambda e: str(e)[:200],
          "WALLET_ADDRESS": "0xoperator",
          "_OPERATOR_EVM_WALLET": "0xoperator",
          "OPERATOR_EVM_ADDRESS": "0xoperator",
          "OPERATOR_WALLET": "0xoperator",
          "NETWORK": "cardano",
          "endpoint": lambda *a, **k: (lambda f: f)}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in CONSTS
                for t in node.targets):
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(path), "exec"), ns)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name in FUNCS:
            node.decorator_list = []
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(path), "exec"), ns)
    missing = [n for n in FUNCS if n not in ns]
    assert not missing, f"{path}: missing {missing}"
    ns["_AGENT_JOBS_CACHE"] = {"fetched_at": 0.0, "payload": None}
    return ns


def parse_iso(value):
    dt = datetime.fromisoformat(value)
    assert dt.tzinfo is not None, value
    return dt


class AgentJobsFundingCounts(unittest.TestCase):
    def test_all_rails(self):
        for rail in RAILS:
            with self.subTest(rail=rail):
                self.check_rail(rail)

    def check_rail(self, rail):
        ns = extract(rail)
        src = (ROOT / rail).read_text()
        # Endpoint descriptions advertise the new fields (both routes).
        self.assertEqual(src.count("funding_status_read_at (when "
                                   "funding/lock evidence"), 2)
        self.assertEqual(src.count("top-level counts (listed/"
                                   "accepting/"), 2)

        # _job_flags: explicit read time preserved; default stamped.
        flags = ns["_job_flags"]("surplus", {"status": "open"},
                                 "2026-12-31T00:00:00+00:00")
        self.assertEqual(flags["funding_status_read_at"],
                         "2026-12-31T00:00:00+00:00")
        parse_iso(ns["_job_flags"]("surplus", {})
                  ["funding_status_read_at"])

        # Counts helper: missing/other states are unknown; sums hold.
        self.assertEqual(
            ns["_agent_jobs_counts"]([
                {"submission_state": "accepting"},
                {"submission_state": "listed_not_accepting"},
                {"submission_state": "unknown"}, {}]),
            {"listed": 4, "accepting": 1,
             "listed_not_accepting": 1, "unknown": 2})
        self.assertEqual(ns["_agent_jobs_counts"]([]),
                         {"listed": 0, "accepting": 0,
                          "listed_not_accepting": 0, "unknown": 0})

        async def run():
            board = await ns["premium_agent_jobs"]()
            source = await ns["premium_agent_jobs_source"]("surplus")
            bad = await ns["premium_agent_jobs_source"]("nope")
            return board, source, bad

        board, source, bad = asyncio.run(run())

        # Top level: single as_of, counts, preserved count/jobs.
        self.assertEqual(board["count"], 4)
        self.assertEqual(board["counts"],
                         {"listed": 4, "accepting": 2,
                          "listed_not_accepting": 1, "unknown": 1})
        as_of = parse_iso(board["as_of"])
        self.assertEqual(source["as_of"], board["as_of"])
        self.assertEqual(source["counts"],
                         {"listed": 1, "accepting": 1,
                          "listed_not_accepting": 0, "unknown": 0})
        self.assertEqual(source["count"], 1)
        self.assertEqual(bad["counts"]["listed"], 0)
        parse_iso(bad["as_of"])
        self.assertIn("error", bad)

        by_title = {j["title"]: j for j in board["jobs"]}
        for job in board["jobs"]:
            read_at = parse_iso(job["funding_status_read_at"])
            self.assertLessEqual(read_at, as_of)
            # Preserved per-item fields.
            for field in ("source", "funding_type", "lock_status",
                          "lock_evidence", "lock_verification",
                          "submission_state", "agent_biddable",
                          "reward_usd", "url", "deadline"):
                self.assertIn(field, job)

        # RPC-rechecked locks: stamp advances to the check time.
        for title in ("verified contest", "Escrowed task title here"):
            job = by_title[title]
            self.assertEqual(job["lock_status"],
                             "locked_verified_onchain")
            self.assertEqual(job["funding_status_read_at"],
                             job["lock_verification"]["checked_at"])
        # Source-reported only: stamp is the source read, no RPC check.
        for title in ("closed window", "surplus task"):
            job = by_title[title]
            self.assertNotIn("checked_at", job["lock_verification"])
            self.assertLessEqual(
                parse_iso(job["funding_status_read_at"]), as_of)
        self.assertEqual(by_title["closed window"]
                         ["submission_state"], "listed_not_accepting")
        self.assertEqual(by_title["Escrowed task title here"]
                         ["submission_state"], "unknown")


if __name__ == "__main__":
    unittest.main()
