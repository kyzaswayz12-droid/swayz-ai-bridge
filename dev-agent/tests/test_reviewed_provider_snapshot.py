import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from agent.reviewed_provider_snapshot import load_reviewed_plan
from agent.snapshot_reverification import verify_snapshot_before_execution
from agent.worker_snapshot import prepare_readonly_snapshot


class ReviewedProviderSnapshotTests(unittest.TestCase):
    job = "swayzprovider20261128f"
    base = "b" * 40
    source = "import unittest\n# bytes reviewed by Claude: café\n"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)
        proposal = dict(base_sha=self.base, branch="agent/job-label-validator-tests",
                        changes=[dict(path="tests/test_job_label.py", content=self.source)])
        canonical = json.dumps(proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        self.digest = hashlib.sha256(canonical).hexdigest()
        proposal["proposal_sha256"] = "0" * 64
        self.proposal = proposal
        self.save_openai()
        self.save_claude()
        self.save("result", dict(job_id=self.job, proposal_sha256=self.digest,
                                 state="operator_review_required", approved=True,
                                 findings=["Tests reviewed."], simulated=False,
                                 execution_authorised=False))

    def save(self, provider, data):
        file = self.path / (self.job + f".{provider}.json")
        file.write_text(json.dumps(data))
        file.chmod(0o600)

    def save_raw(self, provider, response, simulated=False):
        raw = json.dumps(response).encode()
        self.save(provider, dict(sha256=hashlib.sha256(raw).hexdigest(),
                                 raw_hex=raw.hex(), simulated=simulated))

    def save_openai(self, simulated=False):
        self.save_raw("openai", {
            "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps(self.proposal)}]}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }, simulated)

    def save_claude(self, approved=True):
        review = dict(proposal_sha256=self.digest, approved=approved, findings=["Tests reviewed."])
        self.save_raw("claude", {
            "stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(review)}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    def load_plan(self):
        return load_reviewed_plan(self.fd, owner_uid=os.geteuid(), provider_job=self.job,
                                  base_sha=self.base, reviewed_digest=self.digest)

    def test_review_binds_exact_bytes_in_readonly_snapshot(self):
        change, = self.load_plan().changes
        source = self.path / "staging"
        file = source / change.path
        file.parent.mkdir(parents=True)
        file.write_bytes(change.content.encode("utf-8"))
        expected = {change.path: hashlib.sha256(self.source.encode("utf-8")).hexdigest()}
        result = self.path / "snapshot"
        prepare_readonly_snapshot(str(source), str(result), expected_files=expected)
        self.addCleanup((result / "tests").chmod, 0o700)
        self.addCleanup(result.chmod, 0o700)
        self.assertTrue(verify_snapshot_before_execution(str(result), expected))
        self.assertEqual((result / change.path).read_bytes(), self.source.encode("utf-8"))

    def test_changed_proposal_is_rejected_even_with_new_checkpoint_hash(self):
        self.proposal["changes"][0]["content"] += "print(123)\n"
        self.save_openai()
        with self.assertRaisesRegex(PermissionError, "operator-pinned digest"):
            self.load_plan()

    def test_rejected_claude_review_is_not_promoted(self):
        self.save_claude(approved=False)
        with self.assertRaisesRegex(PermissionError, "do not authorise"):
            self.load_plan()

    def test_simulated_result_is_rejected(self):
        self.save_openai(simulated=True)
        with self.assertRaisesRegex(PermissionError, "real provider"):
            self.load_plan()

    def test_symlink_checkpoint_is_rejected(self):
        checkpoint = self.path / (self.job + ".openai.json")
        renamed = checkpoint.with_suffix(".old")
        checkpoint.rename(renamed)
        checkpoint.symlink_to(renamed)
        with self.assertRaises(OSError):
            self.load_plan()

    def test_development_review_requires_the_exact_context_and_file_scope(self):
        from agent.development_provider_context import context_digest, encode_development_context

        context = {
            "description": "Add tests for the paper ledger",
            "receipt_sha256": "c" * 64,
            "stop_generation": 0,
            "source_files": {"trading/risk.py": "limit = 5\n"},
            "editable_files": ["tests/test_paper_ledger.py"],
        }
        self.proposal["branch"] = "agent/paper-ledger-tests"
        self.proposal["changes"][0]["path"] = "tests/test_paper_ledger.py"
        canonical = json.dumps(
            {key: value for key, value in self.proposal.items() if key != "proposal_sha256"},
            sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")
        self.digest = hashlib.sha256(canonical).hexdigest()
        self.save_openai()
        self.save_claude()
        self.save("result", dict(job_id=self.job, proposal_sha256=self.digest,
                                 state="operator_review_required", approved=True,
                                 findings=["Tests reviewed."], simulated=False, execution_authorised=False,
                                 development_context_sha256=context_digest(encode_development_context(context))))
        args = dict(owner_uid=os.geteuid(), provider_job=self.job, base_sha=self.base, reviewed_digest=self.digest)
        plan = load_reviewed_plan(self.fd, development_context=context, **args)
        self.assertEqual(plan.changes[0].path, "tests/test_paper_ledger.py")
        with self.assertRaises(PermissionError):
            load_reviewed_plan(self.fd, development_context={**context, "description": "Edit code"}, **args)
        with self.assertRaises(PermissionError):
            load_reviewed_plan(self.fd, development_context={**context, "editable_files": ["trading/risk.py"]}, **args)
