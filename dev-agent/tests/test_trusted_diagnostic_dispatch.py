import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deployment import swayz_dispatch_slack_provider as dispatch


class TrustedDiagnosticDispatchTests(unittest.TestCase):
    def test_scope_is_derived_from_policy_and_selected_context(self):
        approval = SimpleNamespace(task="test risk", slack_job="slack-"+"a"*24)
        policy = {"development":{"repository":"/root/repo","base_sha":"b"*40,
                   "baseline_files":["tests/test_x.py","risk.py"]},
                  "image_digest":"sha256:"+"c"*64}
        context = {"source_files":{"risk.py":"source"},"editable_files":["tests/test_x.py"]}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dispatch,"CLAIMS",Path(directory)), \
             patch("agent.development_diagnostic_cycle.observe_job") as observe:
            dispatch.record_development_diagnostic(approval,policy,context)
            args, kwargs = observe.call_args
            self.assertEqual(args,(dispatch.JOURNAL,Path(directory)/"development-observations.sqlite3"))
            self.assertEqual(kwargs["job_id"],approval.slack_job)
            self.assertEqual(kwargs["base_sha"],"b"*40)
            self.assertRegex(kwargs["scope_sha256"],r"^[a-f0-9]{64}$")
            first=kwargs["scope_sha256"]
            context["source_files"]["risk.py"]="different text"
            dispatch.record_development_diagnostic(approval,policy,context)
            self.assertEqual(observe.call_args.kwargs["scope_sha256"],first)
            context["editable_files"]=["tests/test_y.py"]
            dispatch.record_development_diagnostic(approval,policy,context)
            self.assertNotEqual(observe.call_args.kwargs["scope_sha256"],first)

    def test_fixed_task_never_records_observation(self):
        with patch("agent.development_diagnostic_cycle.observe_job") as observe:
            dispatch.record_development_diagnostic(SimpleNamespace(task=None),{},None)
            observe.assert_not_called()
