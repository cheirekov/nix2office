"""EasyTier settings, menus and pins; no network or Nix evaluation."""
import copy
import tomllib
import unittest
from unittest.mock import patch

from nix2office.config import ConfigError, DEFAULTS, dump_machine, validate_machine
from nix2office.editors import edit_files
from nix2office.maintenance import render_machine
from nix2office.upstream import required_upstream, selected_packages
from tests.test_wizard_recovery import FakeQ


DISK = "/dev/disk/by-id/ata-EXAMPLE"


def create(**vpn):
    return validate_machine({"disk": DISK, "vpn": vpn})


class EasyTierTests(unittest.TestCase):
    def test_settings_are_validated(self):
        machine = create(easytier=True, easytier_network="office", easytier_ipv4="10.144.144.2/24",
                         easytier_peers=["tcp://vpn.example.com:11010"])
        self.assertEqual(validate_machine(tomllib.loads(dump_machine(machine))), machine)
        for bad in ({"easytier": True}, {"easytier_network": "office"},
                    {"easytier": True, "easytier_network": "office", "easytier_peers": ["vpn.example.com"]},
                    {"easytier": True, "easytier_network": "office", "easytier_ipv4": "10.144.144.999"}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                create(**bad)

    def test_disabled_settings_stay_out_of_machine_toml(self):
        # Older pinned revisions reject unknown keys.
        self.assertNotIn("easytier", dump_machine(create()))
        saved = dump_machine(create(easytier=True, easytier_gui=True, easytier_network="office"))
        cleared = render_machine(saved, {"vpn": {"easytier": False, "easytier_gui": False, "easytier_network": ""}})
        self.assertNotIn("easytier", cleared)

    def test_pins_follow_the_enabled_parts(self):
        machine = create(easytier=True, easytier_gui=True, easytier_network="office")
        self.assertLessEqual({"easytier", "easytier-gui"}, set(selected_packages(machine)))
        machine["role"] = "thin"
        self.assertEqual(selected_packages(machine), ["easytier"])
        self.assertEqual(required_upstream(machine), ["easytier"])
        self.assertEqual(required_upstream(create()), [])

    def test_menu_enables_service_and_cancelled_remote_support_keeps_it(self):
        machine, q = copy.deepcopy(DEFAULTS), FakeQ()
        machine["disk"] = DISK
        q.overrides = {
            "EasyTier услуга": [True],
            "Име на EasyTier мрежата": ["office"],
            "RustDesk — отдалечена поддръжка:": ["consent"],
            "ID server (hbbs), host или host:port:": [None],
        }
        with patch("nix2office.editors.choose_section",
                   side_effect=["vpn", "easytier", None, "support", None]) as menu:
            edit_files(machine, q)
        self.assertEqual([row.key for row in menu.call_args_list[0].args[2]],
                         ["sync", "vpn", "samba", "support", "agent"])
        self.assertEqual((machine["vpn"]["easytier"], machine["vpn"]["easytier_network"]), (True, "office"))
        self.assertEqual(machine["remote_support"], DEFAULTS["remote_support"])

    def test_kiosk_menu_has_no_samba_or_gui(self):
        machine = copy.deepcopy(DEFAULTS)
        machine["role"] = "thin"
        with patch("nix2office.editors.choose_section", side_effect=["vpn", None, None]) as menu:
            edit_files(machine, FakeQ())
        self.assertEqual([row.key for row in menu.call_args_list[0].args[2]], ["vpn", "support", "agent"])
        self.assertNotIn("easytier_gui", [row.key for row in menu.call_args_list[1].args[2]])
