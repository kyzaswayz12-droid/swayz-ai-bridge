import unittest
from unittest.mock import Mock

from agent.development_routing import recommend_route, routing_statistics


class DevelopmentRoutingTests(unittest.TestCase):
    def test_only_pinned_editable_files_match_local_skill(self):
        reference = Mock(return_value={"state": "no_verified_reference"})
        arguments = {"pinned_paths": {"risk.py"}, "editable_paths": {"risk.py"}, "find_reference": reference}
        self.assertEqual(recommend_route("Add a module docstring to risk.py: Risk checks.", **arguments), "local_skill")
        reference.assert_not_called()
        self.assertEqual(recommend_route("Add a module docstring to other.py: Other.", **arguments), "provider")

    def test_verified_reference_and_unfamiliar_task(self):
        reference = Mock(side_effect=[{"state": "verified_reference"}, {"state": "no_verified_reference"}])
        options = {"pinned_paths": (), "editable_paths": (), "find_reference": reference}
        self.assertEqual(recommend_route("Existing task", **options), "verified_reference")
        self.assertEqual(recommend_route("New task", **options), "provider")

    def test_report_uses_actual_provider_calls_and_cleanup(self):
        rows = [
            {"routing_recommendation": "local_skill", "state": "passed",
             "cleanup_verified": True, "provider_calls": 2},
            {"routing_recommendation": "local_skill", "state": "provider_dispatch_failed"},
            {"state": "passed"},
        ]
        result = routing_statistics([{**row, "solution_scope": "a"} for row in rows], "a")
        self.assertEqual(result, {
            "mode": "shadow", "by_recommendation": {
                "local_skill": {"jobs": 2, "verified_passes": 1, "confirmed_provider_calls": 2,
                                "unknown_provider_call_counts": 1}},
            "jobs_without_recommendations": 1,
        })
