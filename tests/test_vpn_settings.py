"""Tailscale auth key settings and secrets; no network or Nix evaluation."""
import copy
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from nix2office import deployment
from nix2office.config import ConfigError, DEFAULTS, dump_machine, validate_machine
from nix2office.editors import edit_vpn
from nix2office.maintenance import render_machine
from nix2office.software import require_vpn_support
from tests.test_wizard_recovery import FakeQ


DISK = "/dev/disk/by-id/ata-EXAMPLE"


def create(**vpn):
    return validate_machine({"disk": DISK, "vpn": vpn})


class TailscaleKeyTests(unittest.TestCase):
    def test_key_needs_tailscale_and_stays_out_of_machine_toml_by_default(self):
        with self.assertRaisesRegex(ConfigError, "vpn.tailscale"):
            create(tailscale_auth_key=True)
        self.assertNotIn("tailscale_auth_key", dump_machine(create(tailscale=True)))
        saved = dump_machine(create(tailscale=True, tailscale_auth_key=True))
        self.assertEqual(validate_machine(tomllib.loads(saved))["vpn"]["tailscale_auth_key"], True)
        cleared = render_machine(saved, {"vpn": {"tailscale_auth_key": False}})
        self.assertNotIn("tailscale_auth_key", cleared)

    def test_disabling_tailscale_in_menu_drops_the_key_setting(self):
        machine, q = copy.deepcopy(DEFAULTS), FakeQ()
        machine["vpn"].update(tailscale=True, tailscale_auth_key=True)
        q.overrides = {"Tailscale": [False]}
        with patch("nix2office.editors.choose_section", side_effect=["tailscale", None]):
            edit_vpn(machine, q)
        self.assertEqual((machine["vpn"]["tailscale"], machine["vpn"]["tailscale_auth_key"]), (False, False))

    def test_secret_is_asked_once_and_passed_only_on_stdin(self):
        machine = create(tailscale=True, tailscale_auth_key=True)
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp)
            with patch.object(deployment, "prompt_password", return_value="TEST-ONLY-key") as ask, \
                    patch.object(deployment, "run") as run:
                run.return_value.stdout = "encrypted\n"
                deployment.prepare_tailscale_secret(machine, dest)
                deployment.prepare_tailscale_secret(machine, dest)
            ask.assert_called_once()
            self.assertEqual((dest / "tailscale.yaml").read_text(), "encrypted\n")
            self.assertFalse(any("TEST-ONLY-key" in str(call.args) for call in run.call_args_list))
            inputs = [call.kwargs["input"] for call in run.call_args_list if "input" in call.kwargs]
            self.assertEqual([json.loads(value) for value in inputs], [{"auth-key": "TEST-ONLY-key"}])

    def test_only_selected_new_settings_need_a_supporting_revision(self):
        with patch("nix2office.software.nix_json", return_value=False) as evaluate:
            require_vpn_support("example", create(tailscale=True)["vpn"])
            evaluate.assert_not_called()
            with self.assertRaisesRegex(ConfigError, "vpn.tailscale_auth_key"):
                require_vpn_support("example", create(tailscale=True, tailscale_auth_key=True)["vpn"])


if __name__ == "__main__":
    unittest.main()
