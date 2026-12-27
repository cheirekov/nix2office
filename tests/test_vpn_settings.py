"""Tailscale auth key and WireGuard profile settings; no network or Nix evaluation."""
import copy
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from nix2office import deployment, wireguard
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


PRIVATE = "A" * 42 + "E="
PUBLIC = "B" * 42 + "E="
SHARED = "C" * 42 + "E="


def conf(extra_interface="", extra_peer="", private=PRIVATE):
    return f"""# laptop
[Interface]
PrivateKey = {private}
Address = 10.9.0.2/32, fd00::2/128
DNS = 10.9.0.1, office.example
MTU = 1380
{extra_interface}
[Peer]
PublicKey = {PUBLIC}
AllowedIPs = 10.9.0.0/24
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = vpn.example.org:51820
PersistentKeepalive = 25
{extra_peer}
"""


class WireGuardTests(unittest.TestCase):
    def setUp(self):
        wireguard._imported.clear()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)
        self.conf = self.dest / "wg.conf"
        self.conf.write_text(conf(extra_peer=f"PresharedKey = {SHARED}"))

    def imported(self):
        machine = create()
        wireguard.import_profile(machine["vpn"], str(self.conf))
        return validate_machine(machine)

    def test_conf_is_split_into_public_settings_and_secret_environment(self):
        machine = self.imported()
        saved = dump_machine(machine)
        for secret in (PRIVATE, SHARED):
            self.assertNotIn(secret, saved)
        vpn = validate_machine(tomllib.loads(saved))["vpn"]
        self.assertEqual(vpn, machine["vpn"])
        self.assertEqual(vpn["wireguard_addresses"], ["10.9.0.2/32", "fd00::2/128"])
        self.assertEqual(vpn["wireguard_allowed_ips"], ["10.9.0.0/24", "0.0.0.0/0", "::/0"])
        self.assertEqual(vpn["wireguard_dns"], ["10.9.0.1", "office.example"])
        self.assertEqual((vpn["wireguard_mtu"], vpn["wireguard_keepalive"], vpn["wireguard_autoconnect"]),
                         (1380, 25, False))
        self.assertEqual(wireguard.imported_env(vpn),
                         f"WG_PRIVATE_KEY={PRIVATE}\nWG_PRESHARED_KEY={SHARED}\n")
        self.assertNotIn("wireguard_", dump_machine(create()))
        wireguard.remove_profile(vpn)
        self.assertEqual(vpn, create()["vpn"])

    def test_unsupported_files_are_refused_without_repeating_values(self):
        second_peer = f"[Peer]\nPublicKey = {PUBLIC}\nAllowedIPs = 10.1.0.0/24"
        cases = (
            (conf(extra_interface="PostUp = echo TEST-ONLY-value"), "PostUp"),
            (conf(extra_interface="PreUp = TEST-ONLY-value"), "PreUp"),
            (conf(extra_interface="Table = TEST-ONLY-value"), "Table"),
            (conf(extra_interface="ListenPort = 51820"), "ListenPort"),
            (conf(extra_peer=second_peer), "точно един"),
            (conf(extra_interface=PRIVATE), "неразпознат ред"),
            (conf(extra_interface="q" * 43 + "="), "неразпознат ред"),
            (conf(private="TEST-ONLY-value"), "PrivateKey"),
            (conf(private=PUBLIC), "съвпада със секретен ключ"),
            (conf(extra_peer=f"PresharedKey = {PUBLIC}"), "съвпада със секретен ключ"),
            (conf().replace(", fd00::2/128", "").replace("10.9.0.1, office", "fd00::1, office"), "IPv6 Address"),
            (conf(extra_interface=f"PrivateKey = {PRIVATE}"), "повече от веднъж"),
        )
        for text, expected in cases:
            with self.subTest(expected=expected), self.assertRaises(ConfigError) as caught:
                wireguard.parse_conf(text)
            message = str(caught.exception)
            self.assertIn(expected, message)
            for secret in (PRIVATE, "TEST-ONLY-value", "q" * 43):
                self.assertNotIn(secret, message)

    def test_secret_of_another_profile_is_not_reused(self):
        machine = self.imported()
        with patch.object(deployment, "run") as run:
            run.return_value.stdout = f"profile_unencrypted: {wireguard.profile_digest(machine['vpn'])}\n"
            deployment.prepare_wireguard_secret(machine, self.dest)
        wireguard._imported.clear()
        self.assertEqual(deployment.wireguard_secret_action(machine["vpn"], self.dest), "")
        with patch.object(deployment, "run") as run:
            deployment.prepare_wireguard_secret(machine, self.dest)
        run.assert_called_once_with("git", "-C", str(self.dest), "add", "wireguard.yaml")
        machine["vpn"]["wireguard_autoconnect"] = True
        self.assertEqual(deployment.wireguard_secret_action(machine["vpn"], self.dest), "")
        machine["vpn"]["wireguard_endpoint"] = "moved.example.org:51820"
        self.assertEqual(deployment.wireguard_secret_action(machine["vpn"], self.dest), "замяна")

    def test_discarded_edit_forgets_its_keys(self):
        machine = self.imported()
        saved = wireguard.pending_imports()
        self.conf.write_text(conf(private="D" * 42 + "E=", extra_peer=f"PresharedKey = {SHARED}"))
        wireguard.import_profile(copy.deepcopy(machine["vpn"]), str(self.conf))
        self.assertIn("D" * 42, wireguard.imported_env(machine["vpn"]))
        wireguard.restore_imports(saved)
        self.assertIn(PRIVATE, wireguard.imported_env(machine["vpn"]))

    def test_secret_file_is_kept_until_a_new_conf_is_imported(self):
        machine = self.imported()
        secret = self.dest / "wireguard.yaml"
        with patch.object(deployment, "run") as run:
            first = f"first\nprofile_unencrypted: {wireguard.profile_digest(machine['vpn'])}\n"
            run.return_value.stdout = first
            deployment.prepare_wireguard_secret(machine, self.dest)
            self.assertEqual(secret.read_text(), first)
            wireguard._imported.clear()
            run.return_value.stdout = "second\n"
            deployment.prepare_wireguard_secret(machine, self.dest)
            self.assertEqual(secret.read_text(), first)
            wireguard.import_profile(machine["vpn"], str(self.conf))
            deployment.prepare_wireguard_secret(machine, self.dest)
            self.assertEqual(secret.read_text(), "second\n")
        self.assertFalse(any(PRIVATE in str(call.args) for call in run.call_args_list))

    def test_missing_secret_needs_the_conf_of_the_recorded_profile(self):
        machine = self.imported()
        wireguard._imported.clear()
        other = self.dest / "other.conf"
        other.write_text(conf().replace("vpn.example.org", "other.example.org"))
        with patch.object(deployment.os, "isatty", return_value=True), \
                patch.object(deployment, "run") as run, \
                patch("builtins.input", return_value=str(other)):
            with self.assertRaisesRegex(ConfigError, "не съответства"):
                deployment.prepare_wireguard_secret(machine, self.dest)
        run.assert_not_called()
        with patch.object(deployment.os, "isatty", return_value=False), \
                self.assertRaises(deployment.PreparationError):
            deployment.prepare_wireguard_secret(machine, self.dest)

    def test_menu_imports_and_removes_the_profile(self):
        machine, q = create(), FakeQ()
        q.notice = lambda message: None
        q.overrides = {"Път до WireGuard .conf файла": [str(self.conf)], "WireGuard профил": ["remove"]}
        with patch("nix2office.editors.choose_section",
                   side_effect=["wireguard_profile", None]) as menu:
            edit_vpn(machine, q)
        self.assertEqual(machine["vpn"]["wireguard_endpoint"], "vpn.example.org:51820")
        self.assertIn("wireguard_profile", [row.key for row in menu.call_args.args[2]])
        with patch("nix2office.editors.choose_section", side_effect=["wireguard_profile", None]):
            edit_vpn(machine, q)
        self.assertEqual(machine["vpn"]["wireguard_public_key"], "")
