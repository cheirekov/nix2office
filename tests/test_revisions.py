"""Verify the checked main update policy without network access."""
import io
import unittest
from unittest.mock import patch

from nix2office.revisions import checked_update, github_json, public_revision


OLD = "a" * 40
NEW = "b" * 40
RUN = {"head_sha": NEW, "head_branch": "main", "event": "push",
       "status": "completed", "conclusion": "success",
       "head_commit": {"timestamp": "2026-12-20T08:00:00Z"}}


class UpdateCheckTests(unittest.TestCase):
    def test_api_credential_is_limited_to_the_original_request(self):
        with patch("nix2office.revisions.GITHUB_TOKEN", "TEST_TOKEN"), \
                patch("nix2office.revisions.urlopen", return_value=io.StringIO("{}")) as open_api:
            self.assertEqual(github_json("storytold/wordcraft", "/releases/latest"), {})
        request = open_api.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/storytold/wordcraft/releases/latest")
        self.assertEqual(request.unredirected_hdrs.get("Authorization"), "Bearer TEST_TOKEN")
        self.assertNotIn("Authorization", request.headers)

    def test_local_git_revision_can_update_to_checked_main(self):
        with patch("nix2office.revisions._github_json", side_effect=[
            {"workflow_runs": [RUN]}, {"status": "ahead"},
        ]) as api:
            result = checked_update(f"git+file:///repo?rev={OLD}")
        self.assertEqual(result.source, public_revision(NEW))
        self.assertIn("/actions/workflows/checks.yml/runs?branch=main&event=push&status=success", api.call_args_list[0].args[0])
        self.assertEqual(api.call_args_list[1].args[0], f"/compare/{OLD}...{NEW}?per_page=1")
        self.assertEqual(result.newer[0].label, f"2026-12-20 ({NEW[:12]})")

    def test_history_offers_verified_ancestors_only_when_requested(self):
        older, divergent = "c" * 40, "d" * 40
        runs = [RUN, {**RUN, "head_sha": OLD}, {**RUN, "head_sha": older},
                {**RUN, "head_sha": divergent}, RUN]
        statuses = {NEW: "ahead", older: "behind", divergent: "diverged"}
        def api(path):
            if "/runs?" in path:
                return {"workflow_runs": runs}
            return {"status": statuses[path.split("...")[1].split("?")[0]]}
        with patch("nix2office.revisions._github_json", side_effect=api) as request:
            result = checked_update(public_revision(OLD), include_previous=True)
            self.assertEqual(request.call_count, 4)
            install = checked_update(public_revision(OLD))
        self.assertEqual([item.source for item in result.newer], [public_revision(NEW)])
        self.assertEqual([item.source for item in result.previous], [public_revision(older)])
        self.assertEqual(install.previous, ())

    def test_rejects_nonmain_unsuccessful_or_invalid_candidates(self):
        for update in ({"head_branch": "dev"}, {"event": "pull_request"},
                       {"conclusion": "failure"}, {"head_sha": "../main"}):
            with self.subTest(update=update), patch("nix2office.revisions._github_json",
                 return_value={"workflow_runs": [{**RUN, **update}]}) as api:
                self.assertIsNone(checked_update(public_revision(OLD)).source)
                api.assert_called_once()

    def test_no_downgrade_and_no_recommendation_for_divergent_revisions(self):
        for status in ("behind", "diverged", "identical"):
            with self.subTest(status=status), patch("nix2office.revisions._github_json", side_effect=[
                {"workflow_runs": [RUN]}, {"status": status},
            ]):
                self.assertIsNone(checked_update(public_revision(OLD)).source)

    def test_existing_revision_or_unavailable_network_keeps_current_pin(self):
        with patch("nix2office.revisions._github_json", return_value={"workflow_runs": [RUN]}) as api:
            self.assertIsNone(checked_update(public_revision(NEW)).source)
            api.assert_called_once()
        with patch("nix2office.revisions._github_json", side_effect=TimeoutError):
            self.assertIsNone(checked_update(public_revision(OLD)).source)
