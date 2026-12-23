"""Verify the checked main update policy without network access."""
import io
import unittest
from unittest.mock import patch

from nix2office.revisions import checked_update, github_json, public_revision
from nix2office.deployment import _flake
from nix2office.system_updates import pin_system, system_pin
from nix2office.upstream import _check


OLD = "a" * 40
NEW = "b" * 40
RUN = {"head_sha": NEW, "head_branch": "main", "event": "push",
       "status": "completed", "conclusion": "success",
       "head_commit": {"timestamp": "2026-12-20T08:00:00Z"}}


class UpdateCheckTests(unittest.TestCase):
    def test_public_release_page_matches_exact_archive_digest_and_date(self):
        repository = "example/drivecraft"
        release = io.BytesIO(b'<relative-time class="no-wrap" datetime="2026-12-21T11:43:07Z">')
        release.url = f"https://github.com/{repository}/releases/tag/v0.30.0"
        assets = io.BytesIO((
            '<clipboard-copy aria-label="Copy to clipboard digest for wrong.zip" '
            f'id="clipboard-button-sha256:{"0" * 64}"></clipboard-copy>'
            '<clipboard-copy aria-label="Copy to clipboard digest for DriveCraft-0.30.0-linux-x64.tar.gz" '
            'id="clipboard-button-sha256:40f718f022388020917559d1afe02ed552807be1021833194227885f02c6a21f">'
            '</clipboard-copy>'
        ).encode())
        with patch("nix2office.upstream.urlopen", side_effect=[release, assets]):
            _, pin, line = _check("drivecraft", {"repository": repository,
                                                "asset": "DriveCraft-{version}-linux-x64.tar.gz"}, "0.23.0")
        self.assertEqual(pin, {"version": "0.30.0", "hash": "sha256-QPcY8CI4gCCRdVnRr+Au1VKAe+ECGDMZQieIXwLGoh8="})
        self.assertIn("0.30.0 (2026-12-21)", line)

    def test_deployment_nixpkgs_overrides_project_input_without_repinning_project(self):
        project = public_revision(OLD)
        first = "github:NixOS/nixpkgs/" + "d" * 40
        second = "github:NixOS/nixpkgs/" + "e" * 40
        private_flake = _flake(project, first)
        self.assertEqual(system_pin(private_flake), first)
        updated_flake = pin_system(private_flake, second)
        self.assertEqual(system_pin(updated_flake), second)
        self.assertIn(f'inputs.nix2office.url = "{project}";', updated_flake)
        self.assertEqual(updated_flake.count('inputs.nix2office.inputs.nixpkgs.follows'), 1)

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
