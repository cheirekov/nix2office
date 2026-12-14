"""Focused checks for the RDP thin-client schema."""
import re
import sys
from pathlib import Path
import tomllib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from nix2office.config import DEFAULTS, ConfigError, dump_machine, validate_machine
from nix2office.thin_client import edit_connections, parse_remote_apps


def machine(role="office", thin=None):
    m = {"disk": "/dev/disk/by-id/ata-EXAMPLE", "role": role}
    if thin is not None:
        m["thin_client"] = thin
    return m


class ThinClientTests(unittest.TestCase):
    def test_new_kiosk_rdp_profile_does_not_redirect_smartcard_without_kep(self):
        deployment = machine("thin", {**DEFAULTS["thin_client"]})
        from copy import deepcopy
        deployment = deepcopy(deployment)
        values = iter(("office", "windows.example.test", "nemo"))
        q = SimpleNamespace(text=lambda *args, **kwargs: SimpleNamespace(ask=lambda: next(values)))
        with patch("nix2office.thin_client.choose_section",
                   side_effect=["profiles:new", "name", "host", "user", "save", "done"]):
            self.assertTrue(edit_connections(deployment, q))
        self.assertNotIn("smartcard", deployment["thin_client"]["redirect"])
        self.assertTrue(deployment["thin_client"]["fullscreen"])

    def test_edit_one_rdp_host_keeps_other_profiles_and_session_settings(self):
        primary = {"name": "accounts", "host": "rdp1.example.test", "user": "demo", "port": 3390,
                   "remote_apps": ["WINWORD.EXE"]}
        secondary = {"name": "shop", "host": "rdp2.example.test", "user": "demo"}
        deployment = validate_machine(machine("thin", {
            "profiles": [primary, secondary], "credentials": "sops",
            "startup": "auto", "startup_profile": "accounts", "unicode_keyboard": True, "gfx": "rfx",
        }))
        expected = {**deployment["thin_client"], "profiles": [
            {**primary, "host": "replacement.example.test"}, dict(secondary),
        ]}
        q = SimpleNamespace(text=lambda *args, **kwargs: SimpleNamespace(ask=lambda: "replacement.example.test"))
        with patch("nix2office.thin_client.choose_section", side_effect=["profiles:0", "host", "save", "done"]):
            self.assertTrue(edit_connections(deployment, q))
        self.assertEqual(deployment["thin_client"], expected)

    def test_default_role_is_office_and_no_profiles(self):
        m = validate_machine({"disk": "/dev/disk/by-id/ata-EXAMPLE"})
        self.assertEqual(m["role"], "office")
        self.assertEqual(m["thin_client"]["profiles"], [])

    def test_hybrid_requires_profiles(self):
        with self.assertRaises(ConfigError):
            validate_machine(machine("hybrid"))

    def test_profiles_roundtrip_with_remote_apps(self):
        m = machine("hybrid", {
            "credentials": "sops",
            "redirect": ["smartcard", "clipboard"],
            "profiles": [
                {"name": "win", "host": "172.16.19.20", "user": "accountant", "port": 3389, "remote_apps": ["Accounting"]},
            ],
        })
        validated = validate_machine(m)
        self.assertEqual(validated["thin_client"]["profiles"][0]["name"], "win")
        restored = validate_machine(tomllib.loads(dump_machine(validated)))
        self.assertEqual(restored, validated)

    def test_rejects_bad_credentials_redirect_profile(self):
        bad = [
            {"credentials": "bad"},
            {"redirect": ["bogus"]},
            {"redirect": ["smartcard", "smartcard"]},
            {"profiles": [{"name": "x", "host": "", "user": "u"}]},
            {"profiles": [{"name": "x", "host": "h", "user": "u", "port": 99999}]},
            {"profiles": [{"name": "x", "host": "h", "user": "u", "remote_apps": ["ok", ""]}]},
            {"profiles": [{"name": "x", "host": "h", "user": "u"}, {"name": "x", "host": "h", "user": "u"}]},
            {"profiles": [{"name": "x", "host": "h", "user": "u", "unknown": "y"}]},
        ]
        for thin in bad:
            with self.subTest(thin=thin):
                with self.assertRaises(ConfigError):
                    validate_machine(machine("hybrid", thin))

    def test_office_ignores_thin_profiles(self):
        m = validate_machine(machine("office", {"profiles": [{"name": "win", "host": "h", "user": "u"}]}))
        self.assertEqual(m["role"], "office")

    def test_fullscreen_is_boolean(self):
        m = validate_machine(machine("thin", {"profiles": [{"name": "x", "host": "h", "user": "u"}]}))
        self.assertFalse(m["thin_client"]["fullscreen"])
        with self.assertRaises(ConfigError):
            validate_machine(machine("thin", {
                "profiles": [{"name": "x", "host": "h", "user": "u"}],
                "fullscreen": "yes",
            }))

    def test_unicode_keyboard_is_boolean(self):
        m = validate_machine(machine("thin", {"profiles": [{"name": "x", "host": "h", "user": "u"}]}))
        self.assertFalse(m["thin_client"]["unicode_keyboard"])
        with self.assertRaises(ConfigError):
            validate_machine(machine("thin", {
                "profiles": [{"name": "x", "host": "h", "user": "u"}],
                "unicode_keyboard": "yes",
            }))

    def test_gfx_default_and_validation(self):
        m = validate_machine(machine("thin", {"profiles": [{"name": "x", "host": "h", "user": "u"}]}))
        self.assertEqual(m["thin_client"]["gfx"], "auto")
        for value in ("rfx", "software"):
            with self.subTest(value=value):
                m = validate_machine(machine("thin", {
                    "profiles": [{"name": "x", "host": "h", "user": "u"}],
                    "gfx": value,
                }))
                self.assertEqual(m["thin_client"]["gfx"], value)
        with self.assertRaises(ConfigError):
            validate_machine(machine("thin", {
                "profiles": [{"name": "x", "host": "h", "user": "u"}],
                "gfx": "bogus",
            }))

    def test_kiosk_portal_and_mixed_profiles_roundtrip(self):
        portal = {"name": "cloud", "url": "https://login.example.org/workspace?a=1&b=2"}
        for settings in (
            {"portals": [portal], "startup": "menu"},
            {"portals": [portal], "profiles": [{"name": "win", "host": "h", "user": "u"}],
             "startup": "auto", "startup_profile": "cloud"},
        ):
            with self.subTest(settings=settings):
                value = validate_machine(machine("thin", settings))
                self.assertEqual(validate_machine(tomllib.loads(dump_machine(value))), value)

    def test_rejects_invalid_portals_and_startup(self):
        portal = {"name": "cloud", "url": "https://login.example.org"}
        for settings in (
            {"portals": [dict(portal, url="http://login.example.org")]},
            {"portals": [dict(portal, url="https://user@host")]},
            {"portals": [portal], "startup_profile": "missing"},
            {"portals": [portal], "startup": "menu", "startup_profile": "cloud"},
            {"portals": [portal], "credentials": "sops"},
            {"portals": [portal], "profiles": [{"name": "cloud", "host": "h", "user": "u"}]},
        ):
            with self.subTest(settings=settings), self.assertRaises(ConfigError):
                validate_machine(machine("thin", settings))

    def test_machine_nix_allowlist_matches_schema(self):
        machine_nix = (Path(__file__).resolve().parents[1] / "modules" / "machine.nix").read_text()
        match = re.search(r"thin_client = \[(.*?)\]", machine_nix, re.S)
        self.assertIsNotNone(match)
        allowed = set(re.findall(r'"([^"]+)"', match.group(1)))
        self.assertEqual(set(DEFAULTS["thin_client"].keys()), allowed)

    def test_remote_apps_keep_spaces_in_paths(self):
        path = r"C:\Program Files (x86)\Info Partner\Expecta\Client\ExpectaClient.exe"
        self.assertEqual(parse_remote_apps(path), [path])
        self.assertEqual(
            parse_remote_apps("Accounting, " + path),
            ["Accounting", path],
        )
        self.assertEqual(parse_remote_apps(" , "), [])
        self.assertEqual(parse_remote_apps('"' + path + '"'), [path])
        self.assertEqual(parse_remote_apps("'" + path + "'"), [path])


if __name__ == "__main__":
    unittest.main()

