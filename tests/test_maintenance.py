"""Maintenance validation and activation boundaries; all remote operations mocked."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
from unittest.mock import patch
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from nix2office import maintenance as m
from nix2office.config import ConfigError,validate_machine
from nix2office.deployment import _flake

SYSTEM='/nix/store/'+'a'*32+'-nixos-system-office1-test'
OLD='/nix/store/'+'b'*32+'-nixos-system-office1-old'
PIN = 'github:cheirekov/nix2office/' + 'a' * 40
HELPER = 'github:cheirekov/nix2office/' + 'b' * 40
EXPLICIT = 'github:cheirekov/nix2office/' + 'c' * 40
MACHINE = """version = 1
hostname = "office1"
disk = "/dev/disk/by-id/ata-EXAMPLE"

[user]
name = "office"
full_name = "Тест"

[apps]
browser = "chromium" # local browser choice
extra = ["vlc", "remmina"]

[vpn]
wireguard = false
"""

class MaintenanceTests(unittest.TestCase):
    def test_existing_rdp_secret_requires_confirmation_for_new_destination(self):
        from copy import deepcopy
        before = validate_machine({
            "disk": "/dev/disk/by-id/ata-EXAMPLE", "role": "hybrid",
            "thin_client": {"credentials": "sops", "profiles": [
                {"name": "accounts", "host": "rdp1.example.test", "user": "demo"},
            ]},
        })
        draft = deepcopy(before)
        profile = draft["thin_client"]["profiles"][0]
        profile.update(name="accounting", remote_apps=["WINWORD.EXE"])
        self.assertEqual(m.reused_rdp_destinations(before, draft, True), [])
        profile["host"] = "rdp2.example.test"
        self.assertEqual(m.reused_rdp_destinations(before, draft, False), [])
        self.assertEqual(m.reused_rdp_destinations(before, draft, True),
                         [("rdp2.example.test", 3389, "demo")])

    def test_interactive_maintenance_opens_dashboard_and_can_cancel(self):
        for flags in ([], ["--apply", "--target", "admin@192.0.2.10"]):
            with self.subTest(flags=flags), patch.object(sys, "argv", ["maintain", *flags]), \
                 patch.object(m.os, "isatty", return_value=True), \
                 patch.object(m, "edit", side_effect=KeyboardInterrupt) as edit, \
                 patch.object(m, "run") as build, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(m.main(), 130)
                edit.assert_called_once_with(Path(".deployment").absolute(), None)
                build.assert_not_called()

    def test_catalog_and_font_validation(self):
        v=validate_machine({'disk':'/dev/disk/by-id/ata-EXAMPLE','fonts':{'microsoft_core':True},'apps':{'extra':['remmina','vlc']}})
        self.assertTrue(v['fonts']['microsoft_core'])
        for bad in (['missing'],['remmina','remmina'],['remmina; sudo foo'],[{}],'remmina'):
            with self.assertRaises(ConfigError):
                validate_machine({'disk':v['disk'],'apps':{'extra':bad}})
        with self.assertRaises(ConfigError):
            validate_machine({'disk':v['disk'],'fonts':{'microsoft_core':'true'}})

    def simulate(self,apply=True,actual='office1',answer='office1',tty=True,bad_password=False):
        machine=validate_machine({'hostname':'office1','disk':'/dev/disk/by-id/ata-EXAMPLE'})
        orig=Path.resolve
        def resolve(p,*args,**kwargs):
            return Path(SYSTEM) if p.name=='result-maintenance' else orig(p,*args,**kwargs)
        def remote(ssh,command,**kwargs):
            if bad_password and 'sudo' in command: raise subprocess.CalledProcessError(1,ssh)
            output=actual if command.endswith('hostname') else OLD
            if command=='readlink -f /run/current-system' and remote.calls>1: output=SYSTEM
            remote.calls+=1
            return subprocess.CompletedProcess(ssh,0,stdout=output+'\n')
        remote.calls=0
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'known_hosts').touch()
            args=['maintain','--deployment',d,'--revision','c'*40]+(['--apply','--target','admin@192.0.2.10'] if apply else [])
            with patch.object(sys,'argv',args),patch.object(m,'load_machine',return_value=machine),patch.object(m,'prepare'),patch.object(m,'pinned_source',return_value='github:owner/repo/'+'c'*40),patch.object(m,'run') as run,patch.object(m,'remote',side_effect=remote) as r,patch.object(m,'transfer') as transfer,patch.object(Path,'resolve',resolve),patch.object(m.os,'isatty',return_value=tty),patch('builtins.input',return_value=answer),patch.object(m.getpass,'getpass',return_value='TEST_ONLY') as password,contextlib.redirect_stdout(io.StringIO()):
                status=m.main()
                return status,r.call_args_list,transfer.call_count,password.call_count

    def test_build_only_never_uses_ssh_or_password(self):
        status,calls,transfers,passwords=self.simulate(apply=False)
        self.assertEqual((status,len(calls),transfers,passwords),(0,0,0,0))

    def test_wrong_target_stops_before_password_and_transfer(self):
        status,calls,transfers,passwords=self.simulate(actual='other')
        self.assertEqual((status,transfers,passwords),(1,0,0))

    def test_declined_activation_stops_before_password(self):
        status,calls,transfers,passwords=self.simulate(answer='no')
        self.assertEqual((status,transfers,passwords),(0,0,0))
        self.assertFalse(any('sudo' in c.args[1] for c in calls))

    def test_noninteractive_activation_is_rejected(self):
        status,calls,transfers,passwords=self.simulate(tty=False)
        self.assertEqual((status,transfers,passwords),(1,0,0))

    def test_failed_password_never_transfers_or_activates(self):
        status,calls,transfers,passwords=self.simulate(bad_password=True)
        self.assertEqual((status,transfers,passwords),(1,0,1))
        self.assertFalse(any('switch-to-configuration' in c.args[1] for c in calls))

    def test_explicit_activation_checks_final_system(self):
        status,calls,transfers,passwords=self.simulate()
        self.assertEqual((status,transfers,passwords),(0,1,1))
        activate=[c.args[1] for c in calls if 'switch-to-configuration' in c.args[1]]
        self.assertEqual(len(activate),1)
        self.assertIn(OLD,activate[0])
        self.assertIn(SYSTEM,activate[0])


class EditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.deployment = Path(temp.name)
        self.machine = self.deployment / "machine.toml"
        self.machine.write_text(MACHINE, encoding="utf-8")
        self.flake = self.deployment / "flake.nix"
        self.flake.write_text("# local flake comment\n" + _flake(PIN), encoding="utf-8")
        (self.deployment / ".nix2office.json").write_text('{"user":"office"}')
        (self.deployment / "secrets.yaml").write_text("TEST_ONLY")
        self.prompts = []
        self.reports = []
        self.output = io.StringIO()

    def edit(self, sections, answers, *, packages=True, select=None, revision=None, rustdesk=None,
             app_fields=("catalog", None), checked=None):
        args = ["maintain", "--edit", "--deployment", str(self.deployment)]
        if revision:
            args += ["--revision", revision]
        responses = iter(answers)

        def prompt(label, **kwargs):
            self.prompts.append((label, kwargs))
            if terminal.details and terminal.section == "Преглед и build":
                self.reports.append(terminal.details)
            return SimpleNamespace(ask=lambda: next(responses))

        q = SimpleNamespace(confirm=prompt, select=prompt, Choice=lambda label, **kw: (label, kw))
        terminal = m.TerminalMenus(q, "Поддръжка")
        resolve = Path.resolve

        def resolve_result(path, *args, **kwargs):
            if path.name == "result-maintenance":
                return Path(SYSTEM)
            return resolve(path, *args, **kwargs)

        def program_selection(draft, q, catalog):
            self.catalog_source = catalog.source if catalog else None
            if select is not None:
                draft["apps"]["packages"] = select
            return True

        with (
            patch.object(m, "TerminalMenus", return_value=terminal),
            patch.dict(m.os.environ, {"NIX2OFFICE_SOURCE": HELPER}),
            patch.object(sys, "argv", args),
            patch.object(m, "choose_section", side_effect=sections) as self.dashboard,
            patch.object(m, "checked_update", return_value=m.UpdateCheck("example update", checked)),
            patch("nix2office.editors.choose_section", side_effect=app_fields),
            patch.object(m, "revision_report", return_value="example versions"),
            patch.object(m, "supports_packages", side_effect=lambda pin: pin != PIN or packages) as self.capability,
            patch.object(m, "choose_software", side_effect=program_selection) as self.software,
            patch.object(m, "choose_remote_support", side_effect=rustdesk),
            patch.object(m.SoftwareCatalog, "check_packages", return_value={"mousepad": "0.6"}) as self.package_check,
            patch.object(m, "prepare_rustdesk_secret") as self.prepare_secret,
            patch.object(m, "run") as self.build,
            patch.object(Path, "resolve", resolve_result),
            contextlib.redirect_stdout(self.output),
        ):
            return m.main()

    def test_package_edit_keeps_compatible_pin_and_nonselected_settings(self):
        original_flake = self.flake.read_bytes()
        self.assertEqual(self.edit(["programs", "review"], [True], select=["mousepad"]), 0)
        self.assertEqual(self.catalog_source, PIN)
        self.capability.assert_called_once_with(PIN)
        self.assertEqual(self.flake.read_bytes(), original_flake)
        result = self.machine.read_text(encoding="utf-8")
        self.assertEqual(result.replace('packages = ["mousepad"]\n', ""), MACHINE)
        self.assertIn('apps.packages: [] → ["mousepad"]', self.reports[0])
        self.assertTrue(self.reports[0].splitlines()[1].startswith("+ Добавяне: mousepad "))
        self.assertNotIn("Nix2office pin:", self.reports[0])
        self.build.assert_called_once()

    def test_legacy_pin_migration_is_optional(self):
        original_flake = self.flake.read_bytes()
        self.assertEqual(self.edit(["programs", "review"], [True, False, True], packages=False), 0)
        self.assertIsNone(self.catalog_source)
        self.assertEqual(self.flake.read_bytes(), original_flake)
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)
        self.build.assert_called_once()

    def test_migration_must_be_selected_and_reviewed(self):
        self.assertEqual(self.edit(["programs", "review"], [True, True, True],
                                   packages=False, select=["mousepad"]), 0)
        self.assertEqual(self.catalog_source, HELPER)
        self.assertEqual(self.flake.read_text(), "# local flake comment\n" + _flake(HELPER))
        self.assertIn(f"Nix2office pin: {PIN} → {HELPER}", self.reports[0])
        self.build.assert_called_once()

    def test_declined_review_then_dashboard_exit_writes_nothing(self):
        original_flake = self.flake.read_bytes()
        self.assertEqual(self.edit(["programs", "review", None], [True, True, False],
                                   packages=False, select=["mousepad"]), 130)
        self.assertEqual(self.flake.read_bytes(), original_flake)
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)
        self.prepare_secret.assert_not_called()
        self.build.assert_not_called()

    def test_update_changes_only_pin(self):
        self.assertEqual(self.edit(["update", "review"], [HELPER, True]), 0)
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)
        self.assertEqual(self.flake.read_text(), "# local flake comment\n" + _flake(HELPER))
        self.assertIn(f"Nix2office pin: {PIN} → {HELPER}", self.reports[0])
        self.capability.assert_not_called()

    def test_checked_update_with_apps_uses_same_revision_for_catalog_and_build(self):
        self.assertEqual(self.edit(["update_apps", "review"], [True], select=["mousepad"],
                                   checked=HELPER), 0)
        first_menu = self.dashboard.call_args_list[0].args[2]
        self.assertIn("update_apps", [entry.key for entry in first_menu])
        self.assertEqual(self.catalog_source, HELPER)
        self.assertIn("+ Добавяне: mousepad", self.reports[0])
        self.assertIn(f"Nix2office pin: {PIN} → {HELPER}", self.reports[0])
        self.assertIn(HELPER, self.flake.read_text())
        self.build.assert_called_once()

    def test_checked_update_only_leaves_apps_and_secrets_untouched(self):
        self.assertEqual(self.edit(["update_only", "review"], [True], checked=HELPER), 0)
        self.software.assert_not_called()
        self.assertEqual(self.machine.read_text(), MACHINE)
        self.assertEqual((self.deployment / "secrets.yaml").read_text(), "TEST_ONLY")
        self.assertIn(HELPER, self.flake.read_text())

    def test_update_proposal_can_be_ignored(self):
        self.assertEqual(self.edit(["programs", "review"], [True], select=["mousepad"],
                                   checked=HELPER), 0)
        self.assertEqual(self.catalog_source, PIN)
        self.assertIn(PIN, self.flake.read_text())

    def test_revision_and_fonts_diff(self):
        self.assertEqual(self.edit(["programs", "review"], [True, True], revision="c" * 40,
                                   app_fields=("microsoft_core", None)), 0)
        settings = tomllib.loads(MACHINE)
        settings["fonts"] = {"microsoft_core": True}
        self.assertEqual(tomllib.loads(self.machine.read_text(encoding="utf-8")), settings)
        self.assertEqual(self.flake.read_text(), "# local flake comment\n" + _flake(EXPLICIT))
        self.assertEqual((self.deployment / "secrets.yaml").read_text(), "TEST_ONLY")
        self.assertIn("fonts.microsoft_core: false → true", self.reports[0])
        self.assertNotIn("fonts.office_fallbacks:", self.reports[0])
        self.prepare_secret.assert_not_called()

    def test_cancelled_field_does_not_change_other_settings(self):
        self.assertEqual(self.edit(["programs", "comma", "review"], [None, True, True],
                                   app_fields=("office_fallbacks", None)), 0)
        settings = tomllib.loads(MACHINE)
        settings["tools"] = {"comma": True}
        self.assertEqual(tomllib.loads(self.machine.read_text(encoding="utf-8")), settings)
        self.assertNotIn("fonts.", self.reports[0])

    def test_rustdesk_secret_is_reviewed_before_preparation(self):
        def enable(draft, q, ask):
            draft["remote_support"].update(
                mode="unattended", id_server="support.example", relay_server="support.example",
                public_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            )

        self.assertEqual(self.edit(["rustdesk", "review", None], [False], rustdesk=enable), 130)
        self.assertIn("rustdesk.yaml: създаване", self.reports[0])
        self.assertIn('remote_support.mode: "off" → "unattended"', self.reports[0])
        self.prepare_secret.assert_not_called()
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)

    def test_empty_packages_are_omitted_when_downgrading(self):
        original = MACHINE.replace("[apps]\n", '[apps]\npackages = ["mousepad"]\n')
        self.assertEqual(m.render_machine(original, {"apps": {"packages": []}}), MACHINE)
