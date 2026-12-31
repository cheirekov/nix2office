"""Maintenance validation and activation boundaries; all remote operations mocked."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from nix2office import maintenance as m
from nix2office.config import ConfigError,validate_machine
from nix2office.deployment import UNFREE_MODULE, _flake, allow_unfree
from nix2office import upstream
from nix2office.system_updates import SystemPin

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
# The same deployment before the standard extras were written to every machine.toml.
WITHOUT_EXTRAS = MACHINE
MACHINE += """
[fonts]
office_fallbacks = true
microsoft_core = true

[devices]
unfree_firmware = true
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


class DashboardDeliveryTests(unittest.TestCase):
    def simulate(self, *, hostname="office1", active=SYSTEM, reboot=False, receipt="Прехвърлени: 2 store paths",
                 has_agent=False, busy=False, joining="inactive"):
        machine = validate_machine({"hostname": "office1", "disk": "/dev/disk/by-id/ata-EXAMPLE"})
        commands = []

        def execute(command, **kwargs):
            commands.append(command)
            operation = command[-1]
            output = ""
            if operation.endswith("hostname"):
                output = hostname
            elif "/etc/nixagent/source.json" in operation:
                output = "yes" if has_agent else ""
            elif "nixagent-join.service" in operation:
                if isinstance(joining, type):
                    raise joining()
                output = joining
            elif busy and "switch-to-configuration" in operation:
                raise subprocess.CalledProcessError(m.AGENT_BUSY, command)
            elif operation == "readlink -f /run/current-system":
                output = active if any("switch-to-configuration" in c[-1] for c in commands) else OLD
            return subprocess.CompletedProcess(command, 0, stdout=output)

        address = "192.0.2.11"
        answers = iter([address, "", "office1"])
        reboot_details = []

        def confirm(*args, **kwargs):
            reboot_details.append(q.details)
            return SimpleNamespace(ask=lambda: reboot)

        q = SimpleNamespace(
            text=lambda *a, **k: SimpleNamespace(ask=lambda: next(answers)),
            operation=lambda title: contextlib.nullcontext(SimpleNamespace(run=execute, status=lambda line: None)),
            password=lambda *a, **k: SimpleNamespace(ask=lambda: "TEST_ONLY"),
            confirm=confirm,
        )
        args = SimpleNamespace(target=None, identity=None, ssh_agent=None, socket=None)
        with tempfile.TemporaryDirectory() as d:
            known = Path(d) / "known_hosts"
            original = "192.0.2.10 ssh-ed25519 TEST\n"
            known.write_text(original)
            with patch.object(m.os, "isatty", return_value=True), \
                    patch.object(m, "transfer", return_value=receipt) as transfer:
                try:
                    result = m.apply_system(Path(SYSTEM), Path(d), machine, args, q)
                except m.PreparationError as error:
                    result = str(error)
            self.reboot_details = reboot_details
            return result, commands, known.read_text(), transfer.call_count

    def test_verified_new_address_is_saved_and_reboot_is_explicit(self):
        for reboot in (False, True):
            with self.subTest(reboot=reboot):
                result, commands, known, transfers = self.simulate(reboot=reboot)
                self.assertIn("Обновено успешно", result)
                self.assertIn("Прехвърлени: 2", result)
                self.assertIn("HostKeyAlias=192.0.2.10", commands[0])
                self.assertEqual(known, "192.0.2.11 ssh-ed25519 TEST\n")
                self.assertEqual(transfers, 1)
                self.assertEqual(any("systemctl reboot" in c[-1] for c in commands), reboot)

    def test_wrong_hostname_preserves_trust_record(self):
        result, commands, known, transfers = self.simulate(hostname="different", reboot=True)
        self.assertIn("Името на машината не съвпада", result)
        self.assertEqual(known, "192.0.2.10 ssh-ed25519 TEST\n")
        self.assertEqual((len(commands), transfers), (1, 0))

    def test_removing_the_agent_needs_consent(self):
        result, commands, _, transfers = self.simulate(has_agent=True)
        self.assertIsNone(result)
        self.assertEqual(transfers, 0)
        self.assertFalse(any("sudo" in c[-1] for c in commands))
        result, _, _, transfers = self.simulate(has_agent=True, reboot=True)
        self.assertIn("Обновено успешно", result)
        self.assertEqual(transfers, 1)

    def test_waiting_for_approval_is_shown(self):
        self.assertNotIn("одобрение", self.simulate()[0])
        for state in ("active", "activating"):
            result = self.simulate(joining=state)[0]
            self.assertIn("Обновено успешно", result)
            self.assertIn("nixagentctl approve", result)
        # The activation has succeeded, also when this last question fails.
        for error in (KeyboardInterrupt, OSError, m.PreparationError):
            self.assertIn("Обновено успешно", self.simulate(joining=error)[0])

    def test_running_agent_update_is_not_reported_as_partial(self):
        result, commands, _, _ = self.simulate(busy=True)
        self.assertIn("Нищо не е променено", result)
        self.assertNotIn("частична", result)
        self.assertTrue(any("flock -n -E 75 --close" in c[-1] for c in commands))

    def test_unverified_activation_never_reboots(self):
        result, commands, _, transfers = self.simulate(active=OLD, reboot=True)
        self.assertIn("Активацията може да е частична", result)
        self.assertEqual(transfers, 1)
        self.assertFalse(any("systemctl reboot" in c[-1] for c in commands))

    def test_transfer_summary_starts_result_and_reboot_details(self):
        for receipt in ("Трансфер: 0 B", "Трансфер: 1 store paths · 56 B (gzip) · под 1 s.",
                        "Трансфер: 40 store paths · 24.0 MiB (gzip) · 3.0 s."):
            with self.subTest(receipt=receipt):
                result, _, _, _ = self.simulate(receipt=receipt)
                self.assertTrue(result.startswith(receipt + "\n"))
                self.assertEqual(self.reboot_details, [result])


class TransferReceiptTests(unittest.TestCase):
    def test_zero_transfer_has_a_receipt_without_starting_pipeline(self):
        status = MagicMock()
        screen = SimpleNamespace(status=status, run=MagicMock(side_effect=[
            SimpleNamespace(stdout=SYSTEM + "\n"), SimpleNamespace(stdout=""),
        ]))
        with patch.object(m.subprocess, "Popen") as start:
            receipt = m.transfer(Path(SYSTEM), ["ssh"], "TEST_ONLY", screen)
        start.assert_not_called()
        self.assertIn("0 B", receipt)
        status.assert_called_with(receipt)

    def test_receipt_reports_size_and_duration_even_without_a_progress_tick(self):
        for elapsed, duration in ((0.1, "под 1 s"), (3.0, "3.0 s")):
            with self.subTest(elapsed=elapsed):
                screen = SimpleNamespace(status=MagicMock(), run=MagicMock(
                    return_value=SimpleNamespace(stdout=SYSTEM + "\n")))
                exporter, compressor, importer = [MagicMock() for _ in range(3)]
                compressor.stdout = io.BytesIO(b"z" * 56)
                importer.stdin = io.BytesIO()
                for process in (exporter, compressor, importer):
                    process.__enter__.return_value = process
                    process.wait.return_value = 0
                with patch.object(m.subprocess, "Popen", side_effect=[exporter, compressor, importer]), \
                        patch.object(m, "monotonic", side_effect=[0, elapsed]):
                    receipt = m.transfer(Path(SYSTEM), ["ssh"], "TEST_ONLY", screen)
                self.assertEqual(receipt, f"Трансфер: 1 store paths · 56 B (gzip) · {duration}.")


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
        check = patch.object(m.SoftwareCatalog, "uncached_packages")
        self.build_check = check.start()
        self.addCleanup(check.stop)

    def edit(self, sections, answers, *, packages=True, select=None, revision=None, rustdesk=None,
             app_fields=("catalog", None), checked=None, apply=False, helper=HELPER, previous=(), system=None,
             published=True, uncached=()):
        args = ["maintain", "--edit", "--deployment", str(self.deployment)]
        if revision:
            args += ["--revision", revision]
        responses = iter(answers)
        self.build_check.side_effect = uncached if isinstance(uncached, Exception) else None
        self.build_check.return_value = [] if isinstance(uncached, Exception) else list(uncached)

        def prompt(label, **kwargs):
            if label == "Следващо действие:":
                return SimpleNamespace(ask=lambda: "Приложи на office1" if apply else "Завърши с локалния build")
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
            patch.dict(m.os.environ, {"NIX2OFFICE_SOURCE": helper}),
            patch.object(sys, "argv", args),
            patch.object(m, "choose_section", side_effect=sections) as self.dashboard,
            patch.object(m, "checked_update", return_value=m.UpdateCheck("example update", checked, previous=previous)),
            patch("nix2office.editors.choose_section", side_effect=app_fields),
            patch.object(m, "revision_report", return_value="example versions"),
            patch.object(m, "check_system_update", return_value=(None, system, "nixos-26.11")),
            patch.object(m.Revision, "label", "2026-12-20 (bbbbbbbbbbbb)"),
            patch.object(m.Revision, "metadata", new_callable=PropertyMock, return_value={},
                         side_effect=None if published else ConfigError("unavailable")),
            patch.object(m, "supports_packages", side_effect=lambda pin: pin != PIN or packages) as self.capability,
            patch.object(m, "choose_software", side_effect=program_selection) as self.software,
            patch("nix2office.remote_support.choose", side_effect=rustdesk),
            patch.object(m.SoftwareCatalog, "check_packages", return_value={"mousepad": "0.6"}) as self.package_check,
            patch.object(m, "prepare_rustdesk_secret") as self.prepare_secret,
            patch.object(m, "run") as self.build,
            patch.object(terminal, "operation",
                         side_effect=lambda title: contextlib.nullcontext(SimpleNamespace(run=self.build))),
            patch.object(terminal, "result") as self.result,
            patch.object(m, "apply_system", return_value="Обновено успешно") as self.apply,
            patch.object(Path, "resolve", resolve_result),
            contextlib.redirect_stdout(self.output),
        ):
            return m.main()

    def test_apply_from_build_result_without_cli_flags(self):
        self.assertEqual(self.edit(["review"], [True], apply=True), 0)
        self.assertEqual(self.apply.call_args.args[0], Path(SYSTEM))
        self.assertFalse(self.apply.call_args.args[3].apply)
        self.result.assert_called_once_with("Резултат от поддръжката", "Обновено успешно")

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

    def test_package_without_ready_build_can_be_kept_removed_or_left_for_later(self):
        sections = ["programs", "review"]
        self.assertEqual(self.edit(sections + [None], ["back"], select=["mousepad"],
                                   uncached=["mousepad"]), 130)
        self.build.assert_not_called()
        label, options = self.prompts[-1]
        self.assertEqual((label, options["default"]), ("Пакети без готов build:", "back"))
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)

        self.reports.clear()
        self.assertEqual(self.edit(sections, ["remove", True], select=["mousepad"],
                                   uncached=["mousepad"]), 0)
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)
        self.assertNotIn("+ Добавяне: mousepad", self.reports[-1])

        self.assertEqual(self.edit(sections, ["build", True], select=["mousepad"],
                                   uncached=["mousepad"]), 0)
        self.assertIn('packages = ["mousepad"]', self.machine.read_text(encoding="utf-8"))
        self.assertIn("Няма готов build за: mousepad.", self.reports[-1])

    def test_unavailable_build_check_is_noted_and_review_continues(self):
        self.assertEqual(self.edit(["programs", "review"], [True], select=["mousepad"],
                                   uncached=ConfigError("Проверката за готови build-ове не успя.")), 0)
        self.assertIn("Продължавам без нея.", self.reports[-1])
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

    def test_nixpkgs_update_keeps_project_revision_and_writes_only_after_review(self):
        system = SystemPin("github:NixOS/nixpkgs/" + "d" * 40, 1798000000)
        original = self.flake.read_bytes()
        self.assertEqual(self.edit(["update", "review", None], ["system", False], system=system), 130)
        self.assertEqual(self.flake.read_bytes(), original)
        self.build.assert_not_called()
        self.assertEqual(self.edit(["update", "review"], ["system", True], system=system), 0)
        self.assertIn(f'inputs.nix2office.url = "{PIN}";', self.flake.read_text())
        self.assertIn(f'inputs.nixpkgs.url = "{system.ref}";', self.flake.read_text())
        self.assertIn('inputs.nix2office.inputs.nixpkgs.follows = "nixpkgs";', self.flake.read_text())
        self.assertEqual(self.machine.read_text(), MACHINE)
        self.apply.assert_not_called()

    def test_previous_project_revision_requires_explicit_selection(self):
        from nix2office.revisions import RevisionOption

        older = RevisionOption(EXPLICIT, "2026-12-10 (cccccccccccc)")
        self.assertEqual(self.edit(["update", "review"], [EXPLICIT, True], previous=(older,)), 0)
        options = self.prompts[0][1]
        self.assertEqual(options["default"], "keep")
        self.assertIn(("По-стар Nix2office · cccccccccccc", {"value": EXPLICIT}),
                      options["choices"])
        self.assertIn(f"Nix2office pin: {PIN} → {EXPLICIT}", self.reports[0])
        self.apply.assert_not_called()

    def test_upstream_update_writes_verified_pin_only_after_review(self):
        configured = MACHINE.replace('["vlc", "remmina"]', '["vlc", "remmina", "drivecraft"]')
        self.machine.write_text(configured)
        original_flake = self.flake.read_bytes()
        release = {
            "tag_name": "v0.30.0", "draft": False, "prerelease": False,
            "assets": [{
                "name": "DriveCraft-0.30.0-linux-x64.tar.gz",
                "digest": "sha256:40f718f022388020917559d1afe02ed552807be1021833194227885f02c6a21f",
            }],
        }
        with patch.object(upstream, "upstream_packages", return_value=upstream.UPSTREAM_PACKAGES), \
                patch.object(upstream, "_latest_release", return_value=release) as latest:
            self.assertEqual(self.edit(["update", "review", None], ["upstream", False]), 130)
            self.assertEqual(self.machine.read_text(), configured)
            self.build.assert_not_called()
            self.assertEqual(self.edit(["update", "review"], ["upstream", True]), 0)
        self.assertEqual([call.args for call in latest.call_args_list],
                         [("fballiano/drivecraft",), ("fballiano/drivecraft",)])
        self.assertEqual(self.flake.read_bytes(), original_flake)
        settings = tomllib.loads(configured)
        settings["apps"]["upstream_pins"] = {
            "drivecraft": {"version": "0.30.0", "hash": "sha256-QPcY8CI4gCCRdVnRr+Au1VKAe+ECGDMZQieIXwLGoh8="},
        }
        self.assertEqual(tomllib.loads(self.machine.read_text()), settings)
        self.build.assert_called_once()
        self.apply.assert_not_called()

    def test_upstream_update_skips_unusable_release_and_keeps_system_choices(self):
        self.machine.write_text(MACHINE.replace('["vlc", "remmina"]', '["vlc", "remmina", "drivecraft"]'))
        release = {"tag_name": "v0.30.0", "draft": False, "prerelease": False,
                   "assets": [{"name": "DriveCraft-0.30.0-linux-x64.tar.gz"}]}
        with patch.object(upstream, "upstream_packages", return_value=upstream.UPSTREAM_PACKAGES), \
                patch.object(upstream, "_latest_release", return_value=release):
            self.assertEqual(self.edit(["update", None], [PIN], helper=""), 130)
        self.assertEqual([choice[1]["value"] for choice in self.prompts[-1][1]["choices"]], ["keep", "custom"])
        self.assertNotIn("upstream_pins", self.machine.read_text())
        self.build.assert_not_called()

    def test_update_allows_explicit_pin_without_helper_revision(self):
        with patch.object(m.Path, "cwd", return_value=self.deployment), \
                patch.object(m, "pick_explicit_revision", return_value=EXPLICIT) as pick:
            self.assertEqual(self.edit(["update", "review"], ["custom", True], helper=""), 0)
        pick.assert_called_once()
        label, options = self.prompts[0]
        self.assertEqual(label, "Ревизия за следващия build:")
        self.assertEqual([choice[1]["value"] for choice in options["choices"]], ["keep", "custom"])
        self.assertEqual(options["default"], "keep")
        self.assertIn(f"Nix2office pin: {PIN} → {EXPLICIT}", self.reports[0])
        self.assertEqual(self.flake.read_text(), "# local flake comment\n" + _flake(EXPLICIT))
        self.assertEqual(self.machine.read_text(), MACHINE)
        self.apply.assert_not_called()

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
        settings = tomllib.loads(MACHINE)
        self.machine.write_text(MACHINE.replace("microsoft_core = true", "microsoft_core = false"), encoding="utf-8")
        self.assertEqual(self.edit(["review"], [True], revision="c" * 40), 0)
        self.assertEqual(tomllib.loads(self.machine.read_text(encoding="utf-8")), settings)
        self.assertEqual(self.flake.read_text(), "# local flake comment\n" + _flake(EXPLICIT))
        self.assertEqual((self.deployment / "secrets.yaml").read_text(), "TEST_ONLY")
        self.assertIn("fonts.microsoft_core: false → true", self.reports[0])
        self.assertNotIn("fonts.office_fallbacks:", self.reports[0])
        self.prepare_secret.assert_not_called()

    def test_cancelled_field_does_not_change_other_settings(self):
        self.assertEqual(self.edit(["programs", "comma", "review"], [None, True, True],
                                   app_fields=("browser", None)), 0)
        settings = tomllib.loads(MACHINE)
        settings["tools"] = {"comma": True}
        self.assertEqual(tomllib.loads(self.machine.read_text(encoding="utf-8")), settings)
        self.assertNotIn("fonts.", self.reports[0])

    def test_absent_standard_extras_are_written_for_an_older_pin(self):
        self.machine.write_text(WITHOUT_EXTRAS, encoding="utf-8")
        self.assertEqual(self.edit(["review"], [True]), 0)
        settings = tomllib.loads(self.machine.read_text(encoding="utf-8"))
        self.assertEqual(settings["fonts"], {"microsoft_core": True})
        self.assertEqual(settings["devices"], {"unfree_firmware": True})
        self.assertIn("fonts.microsoft_core: false → true", self.reports[0])
        self.assertIn("devices.unfree_firmware: false → true", self.reports[0])

    def test_saved_deployment_gets_standard_extras_once(self):
        self.machine.write_text(WITHOUT_EXTRAS + "\n[devices]\nunfree_firmware = false # keep comment\n", encoding="utf-8")
        self.assertTrue(m.write_standard_extras(self.deployment))
        text = self.machine.read_text(encoding="utf-8")
        self.assertIn("unfree_firmware = true  # keep comment", text)
        self.assertTrue(all(tomllib.loads(text)["fonts"].values()))
        self.assertFalse(m.write_standard_extras(self.deployment))

    def test_older_deployment_flake_allows_unfree_once(self):
        current = "# local flake comment\n" + _flake(PIN)
        older = current.replace(f"          {UNFREE_MODULE}\n", "")
        self.assertNotIn("allowUnfree", older)
        self.flake.write_text(older)
        self.assertEqual(self.edit(["programs", "review"], [True], select=["mousepad"]), 0)
        self.assertEqual(self.flake.read_text(), current)
        self.assertIn("flake.nix: разрешаване на unfree пакетите", self.reports[0])
        self.assertFalse(m.write_standard_extras(self.deployment))
        self.flake.write_text(older)
        self.assertTrue(m.write_standard_extras(self.deployment))
        self.assertEqual(self.flake.read_text(), current)

    def test_hand_written_unfree_setting_is_left_alone(self):
        disabled = _flake(PIN).replace("allowUnfree = true", "allowUnfree = false")
        self.assertIsNone(allow_unfree(disabled))
        self.assertIsNone(allow_unfree("{ outputs = _: { }; }\n"))

    def test_unpublished_helper_revision_is_not_offered(self):
        for published in (True, False):
            with self.subTest(published=published):
                self.prompts.clear()
                self.assertEqual(self.edit(["update", "review"], ["keep", True], published=published), 0)
                label, options = next(item for item in self.prompts if item[0] == "Ревизия за следващия build:")
                offered = [value["value"] for _, value in options["choices"]]
                self.assertEqual(HELPER in offered, published)

    def test_rustdesk_secret_is_reviewed_before_preparation(self):
        def enable(draft, q, ask):
            draft["remote_support"].update(
                mode="unattended", id_server="support.example", relay_server="support.example",
                public_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            )

        self.assertEqual(self.edit(["files", "review", None], [False], rustdesk=enable,
                                   app_fields=("support", None)), 130)
        self.assertIn("rustdesk.yaml: създаване", self.reports[0])
        self.assertIn('remote_support.mode: "off" → "unattended"', self.reports[0])
        self.prepare_secret.assert_not_called()
        self.assertEqual(self.machine.read_text(encoding="utf-8"), MACHINE)

    def test_empty_packages_are_omitted_when_downgrading(self):
        original = MACHINE.replace("[apps]\n", '[apps]\npackages = ["mousepad"]\n')
        self.assertEqual(m.render_machine(original, {"apps": {"packages": []}}), MACHINE)
