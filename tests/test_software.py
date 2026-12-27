"""Verify catalog selection and version changes without network calls in CI."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from nix2office.config import ConfigError, DEFAULTS, dump_machine, validate_machine
from nix2office.software import (SoftwareCatalog, choose_software, locked_nixpkgs, missing_builds,
                                 show_package_changes)
from tests.test_wizard_recovery import FakeQ


DISK = "/dev/disk/by-id/ata-EXAMPLE"
OLD_REF = "github:NixOS/nixpkgs/" + "a" * 40
NEW_REF = "github:NixOS/nixpkgs/" + "b" * 40


def deployment_lock(rev):
    return {
        "root": "root",
        "nodes": {
            "root": {"inputs": {"nix2office": "project"}},
            "project": {"inputs": {"nixpkgs": "system", "nix-index-database": "comma"}},
            "system": {"locked": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": rev}},
            "comma": {"inputs": {"nixpkgs": "other"}},
            "other": {"locked": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": "c" * 40}},
        },
    }


class SoftwareTests(unittest.TestCase):
    def test_roundtrip_keeps_managed_selections_and_validates_attributes(self):
        create = lambda attrs: validate_machine({
            "disk": DISK, "apps": {"extra": ["drivecraft"], "packages": attrs},
        })
        machine = create(["mousepad", "xfce.ristretto"])
        self.assertEqual(validate_machine(tomllib.loads(dump_machine(machine))), machine)
        self.assertEqual(machine["apps"]["browser"], "firefox-esr")
        self.assertNotIn("packages", tomllib.loads(dump_machine(create([])))["apps"])
        for attrs in (["github:other/repo"], ["foo..bar"], ["mousepad", "mousepad"],
                      ["rustdesk"], ["firefox-esr"], ["xfce.firefox"], ["libreoffice-fresh"]):
            with self.subTest(attrs=attrs), self.assertRaises(ConfigError):
                create(attrs)

    def test_search_redirects_alias_of_managed_package(self):
        catalog = SoftwareCatalog("example")
        catalog.nixpkgs = NEW_REF
        catalog.unfree = True
        rows = [{"attr": "test-firefox-alias", "name": "firefox", "version": "1", "description": "Browser"}]
        with patch("nix2office.software.evaluate", return_value=rows):
            self.assertEqual(catalog.search("test-firefox-alias")[0][2], "managed")
            with self.assertRaisesRegex(ConfigError, "Браузър по подразбиране"):
                catalog.check_packages(["test-firefox-alias"])

    def test_shared_menu_adds_and_removes_search_result(self):
        catalog = SoftwareCatalog("example")
        catalog.unfree = True
        machine = copy.deepcopy(DEFAULTS)
        machine["role"] = "hybrid"
        machine["apps"]["extra"] = ["vlc"]
        q = FakeQ()
        q.details = ""
        q.overrides = {
            "Име на пакет или задача": ["mousepad"],
            "Отбележи пакетите, които да останат в избора": [[("mousepad", "packages"), ("remmina", "extra")]],
        }
        results = [("mousepad", "Mousepad", "packages"), ("remmina", "Remmina", "extra")]
        with patch.object(catalog, "search", return_value=results), \
             patch("nix2office.software.choose_section", side_effect=["search", "done"]):
            self.assertTrue(choose_software(machine, q, catalog))
        self.assertEqual(machine["apps"]["packages"], ["mousepad"])
        self.assertEqual(machine["apps"]["extra"], ["vlc", "remmina"])
        q.overrides["Махни отметката за премахване"] = [[("vlc", "extra")], [("vlc", "extra")]]
        with patch("nix2office.software.choose_section", side_effect=["selected", None, "discard"]):
            self.assertFalse(choose_software(machine, q, catalog))
        self.assertEqual(machine["apps"]["packages"], ["mousepad"])
        with patch("nix2office.software.choose_section", side_effect=["selected", "done"]):
            self.assertTrue(choose_software(machine, q, catalog))
        self.assertEqual(machine["apps"]["packages"], [])
        self.assertEqual(machine["apps"]["extra"], ["vlc"])

    def test_wine_is_visible_and_can_be_kept_when_leaving_catalog(self):
        catalog = SoftwareCatalog("example")
        catalog.unfree = True
        machine = copy.deepcopy(DEFAULTS)
        q = FakeQ()
        q.details = ""
        q.overrides = {
            "Име на пакет или задача": ["wine"],
            "Отбележи пакетите, които да останат в избора": [[("wine", "packages")]],
        }
        with patch.object(catalog, "search", return_value=[("wine", "Wine 11.0", "packages")]), \
                patch("nix2office.software.choose_section", side_effect=["search", None, "done"]) as navigate:
            self.assertTrue(choose_software(machine, q, catalog))
        self.assertIn("+ wine", navigate.call_args_list[1].args[1])
        self.assertEqual(navigate.call_args_list[1].kwargs["default"], "done")
        self.assertIn("+ wine", navigate.call_args.args[2][0].detail)
        self.assertEqual(machine["apps"]["packages"], ["wine"])

    def test_only_packages_listed_for_local_build_are_reported(self):
        drvs = ["/nix/store/a-cline.drv", "/nix/store/b-mousepad.drv"]
        fetched = "these 2 paths will be fetched (1.0 MiB download):\n  /nix/store/b-mousepad.drv\n"
        cases = (
            ("this derivation will be built:\n  /nix/store/a-cline.drv\n" + fetched, ["cline"]),
            ("these 2 derivations will be built:\n  /nix/store/c-node_modules.drv\n"
             "  /nix/store/a-cline.drv\n" + fetched, ["cline"]),
            (fetched, []),
            ("", []),
        )
        catalog = SoftwareCatalog("example", NEW_REF)
        for stderr, expected in cases:
            with self.subTest(stderr=stderr), patch("nix2office.software.evaluate", return_value=drvs), \
                    patch("nix2office.software.subprocess.run") as run:
                run.return_value.stderr = stderr
                self.assertEqual(catalog.uncached_packages(["cline", "mousepad"]), expected)
                self.assertEqual(run.call_args.args[0][-2:], [drv + "^*" for drv in drvs])
                self.assertIn("--dry-run", run.call_args.args[0])

    def test_unreachable_cache_is_not_reported_as_missing_builds(self):
        catalog = SoftwareCatalog("example", NEW_REF)
        with patch("nix2office.software.evaluate", return_value=["/nix/store/a-cline.drv"]), \
                patch("nix2office.software.subprocess.run") as run:
            run.return_value.stderr = ("warning: unable to download 'https://cache.nixos.org/x'\n"
                                       "this derivation will be built:\n  /nix/store/a-cline.drv\n")
            missing, note = missing_builds(catalog, ["cline"])
        self.assertEqual(missing, [])
        self.assertIn("кешът е недостъпен", note)

    def test_built_in_fonts_are_not_added_as_packages(self):
        with self.assertRaisesRegex(ConfigError, "вече включени"):
            validate_machine({"disk": DISK, "apps": {"packages": ["corefonts"]}})

    def test_unfree_results_are_searched_unless_the_deployment_cannot_build_them(self):
        rows = [{"attr": "test-editor", "name": "test-editor", "version": "1",
                 "description": "Editor", "unfree": True}]
        for options, expected in (({}, True), ({"unfree": False}, False)):
            with self.subTest(expected=expected), \
                    patch("nix2office.software.evaluate", return_value=rows) as evaluate:
                catalog = SoftwareCatalog("example", NEW_REF, **options)
                self.assertIn("unfree · Editor", catalog.search("test-editor")[0][1])
                self.assertIs(evaluate.call_args.kwargs["unfree"], expected)

    def test_cyberus_pin_is_addressable_by_its_locked_archive_hash(self):
        lock = deployment_lock("a" * 40)
        url = f"https://channels.cyberus-linux.com/permanent/ctrlos-{'a' * 40}.tar.xz"
        lock["nodes"]["system"]["locked"] = {
            "type": "tarball", "url": url, "narHash": "sha256-" + "A" * 43 + "=",
        }
        self.assertEqual(locked_nixpkgs(lock, deployment=True),
                         f"tarball+{url}?narHash=sha256-{'A' * 43}%3D")

    def test_update_compares_system_pins_and_names_unavailable_package(self):
        catalog = SoftwareCatalog("example")
        catalog.nixpkgs = NEW_REF
        catalog.unfree = True
        self.assertEqual(locked_nixpkgs(deployment_lock("a" * 40), deployment=True), OLD_REF)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "flake.lock"
            path.write_text(json.dumps(deployment_lock("a" * 40)))
            rows = [
                [{"attr": "mousepad", "name": "mousepad", "version": "0.7.0"}],
                [{"attr": "mousepad", "name": "mousepad", "version": "0.6.5"}],
            ]
            with patch("nix2office.software.evaluate", side_effect=rows), contextlib.redirect_stdout(io.StringIO()) as output:
                show_package_changes(catalog, path, ["mousepad", "ristretto"], ["mousepad"])
            self.assertIn("Обновяване: mousepad 0.6.5 → 0.7.0", output.getvalue())
            self.assertIn("Премахване: ristretto", output.getvalue())
            with patch("nix2office.software.evaluate", return_value=[None]):
                with self.assertRaisesRegex(ConfigError, "mousepad: пакетът липсва"):
                    show_package_changes(catalog, path, ["mousepad"], ["mousepad"])
