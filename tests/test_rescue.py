"""Exercise destructive-install boundaries with fake SSH/build commands only."""
import base64
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from nix2office import rescue
from nix2office.config import ConfigError, validate_machine
from nix2office.hardware import parse_probe, recommendation
from nix2office.revisions import RevisionOption, UpdateCheck
from nix2office.ssh_keys import fingerprint
from nix2office.tui import INSTALL_PROGRESS_PREFIX
from nix2office.wizard import Cancelled
from tests.test_assistant import inventory_text


class DiscoveryTests(unittest.TestCase):
    def test_device_facts_drive_recommendations(self):
        raw = inventory_text().replace('N2O_GPU=i915', 'N2O_PCI=030000:10de:1c82:nouveau 028000:14e4:43a0:unbound\nN2O_USB=0bda:b723\nN2O_BLUETOOTH=1\nN2O_GPU=i915')
        inv = parse_probe(raw)
        self.assertTrue(inv['bluetooth_detected'])
        notes = '\n'.join(recommendation(inv)['notes'])
        self.assertIn('NVIDIA', notes)
        self.assertIn('028000:14e4:43a0:unbound', notes)
        self.assertIn('Blueman', notes)

    def test_dotted_user_and_optional_features_roundtrip(self):
        from nix2office.config import dump_machine
        import tomllib
        m = validate_machine({'disk':'/dev/disk/by-id/ata-EXAMPLE', 'user':{'name':'yordan.cheyrekov'}, 'apps':{'artcraft':True}, 'devices':{'bluetooth':True}})
        self.assertEqual(validate_machine(tomllib.loads(dump_machine(m))), m)
        with self.assertRaises(ConfigError):
            validate_machine({'disk':'/dev/disk/by-id/ata-EXAMPLE', 'devices':{'bluetooth':'true'}})

    def test_fingerprint_matches_openssh(self):
        with tempfile.TemporaryDirectory() as d:
            key = Path(d)/'key'
            subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(key)],check=True)
            public = key.with_suffix('.pub').read_text().strip()
            fp = subprocess.check_output(['ssh-keygen','-lf',str(key.with_suffix('.pub'))],text=True).split()[1]
            self.assertEqual(fingerprint(public),fp)


class RescueBoundaries(unittest.TestCase):
    def simulate(self, confirms, typed='wrong-disk', failure=False, fresh=False, install_failure=None, *,
                 dashboard=False, choose_newer=False, transfer_receipt=None):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        destination = Path(private.name) / '.deployment'
        destination.mkdir()
        (destination / 'machine.toml').touch()
        self.destination = destination
        args = SimpleNamespace(config=None, update=False, check=False, probe=False, recommend=False,
            hardware_json=None, ssh_socket=None, ssh_config=None, target='192.0.2.10', output=destination,
            resume=not (fresh or dashboard), prepared=fresh and not dashboard, project=Path('/tmp'), source=None)
        machine = validate_machine({'disk':'/dev/disk/by-id/ata-EXAMPLE'})
        old_source = 'github:owner/repo/'+'a'*40
        new_source = 'github:owner/repo/'+'b'*40
        newer = (RevisionOption(new_source, '2026-12-20 (bbbbbbbbbbbb)'),) if choose_newer else ()
        updates = UpdateCheck('Проверено обновяване', new_source if newer else None, newer)
        inventory = parse_probe(inventory_text())
        calls = []
        statuses = []
        def execute(command, **kwargs):
            calls.append(command)
            if failure and 'sudo -n true' in command[-1]:
                raise subprocess.CalledProcessError(1, command)
            if '--execute' in command and install_failure:
                if install_failure != 'transfer':
                    Path(command[command.index('--format-marker') + 1]).touch()
                raise subprocess.CalledProcessError(1, command)
            if '--resume' in command and install_failure == 'unmounted':
                raise subprocess.CalledProcessError(1, command)
            if '--execute' in command and transfer_receipt:
                emit = kwargs['on_line']
                self.assertFalse(emit('nixos-install output'))
                self.assertTrue(emit(INSTALL_PROGRESS_PREFIX + 'stage\tПрехвърляне към SSD · 5.0 MiB/s'))
                self.assertTrue(emit(INSTALL_PROGRESS_PREFIX + 'transfer\t' + transfer_receipt))
                self.assertTrue(emit(INSTALL_PROGRESS_PREFIX + 'stage\tИнсталиране на bootloader-а…'))
            return subprocess.CompletedProcess(command,0,stdout='192.0.2.10 ssh-ed25519 AAAA\n')
        with patch('questionary.confirm') as confirm, patch('questionary.text') as text, \
             patch('questionary.password') as password, \
             patch('questionary.select') as select, patch.object(rescue, 'checked_update', return_value=updates), \
             patch.object(rescue, 'check_system_update', return_value=(None, None, 'nixos-26.11')), \
             patch.object(rescue,'check_destination'), patch.object(rescue,'pinned_source',return_value=old_source), \
             patch.object(rescue,'load_machine',return_value=machine), \
             patch.object(rescue,'probe',return_value=inventory), \
             patch.object(rescue,'wizard',return_value=(machine,destination,False,'github:owner/repo/'+'b'*40)) as wizard, \
             patch.object(rescue,'prepare',return_value=destination) as prepare, \
             patch.object(rescue.subprocess,'run',side_effect=execute), \
             patch.object(rescue.subprocess,'check_output',return_value='SHA256:EXAMPLE'), \
             patch.object(rescue.TerminalMenus, 'operation',
                          side_effect=lambda title: contextlib.nullcontext(SimpleNamespace(run=execute, status=statuses.append))), \
             patch.object(rescue.TerminalMenus, 'result') as result:
            confirm.return_value.ask.side_effect = confirms
            password.return_value.ask.return_value = 'rescue-only-secret'
            text.return_value.ask.return_value = typed
            select.return_value.ask.return_value = new_source
            try:
                rescue.install(args)
            except (Cancelled,subprocess.CalledProcessError):
                pass
        self.details = result.call_args.args[1] if result.called else ""
        self.statuses = statuses
        if dashboard:
            wizard.assert_called_once()
            self.assertTrue(wizard.call_args.kwargs['sectioned'])
            self.assertIs(wizard.call_args.kwargs['inventory'], inventory)
            self.assertEqual(prepare.call_args.args[2], 'github:owner/repo/'+'b'*40)
        if choose_newer:
            self.assertEqual(wizard.call_args.args[1], new_source)
            self.assertEqual(select.call_args.kwargs['default'], old_source)
            self.assertIn("Проверен Nix2office · bbbbbbbbbbbb", [choice.title for choice in select.call_args.kwargs['choices']][1])
        return calls

    def test_unconfirmed_host_never_authenticates_or_builds(self):
        calls=self.simulate([False])
        self.assertFalse(any('-fN' in c or c[0]=='nix' for c in calls))

    def test_nonrescue_never_builds_or_installs(self):
        calls=self.simulate([True],failure=True)
        self.assertFalse(any(c[0]=='nix' or '--execute' in c for c in calls))

    def test_declined_install_never_executes(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            calls=self.simulate([True,False])
        self.assertIn('--resume',self.details)
        self.assertNotIn('--prepared',self.details)
        self.assertTrue(any(c[0]=='nix' for c in calls))
        self.assertFalse(any('--execute' in c for c in calls))

    def test_wrong_disk_confirmation_never_executes(self):
        calls=self.simulate([True,True])
        self.assertFalse(any('--execute' in c for c in calls))

    def test_fresh_dashboard_still_requires_exact_disk_confirmation(self):
        with contextlib.redirect_stdout(io.StringIO()):
            calls = self.simulate([True, True], dashboard=True)
        self.assertTrue(any(c[0] == 'nix' for c in calls))
        self.assertFalse(any('--execute' in c for c in calls))

    def test_newer_revision_offered_before_fresh_install_build(self):
        calls = self.simulate([True, False], dashboard=True, choose_newer=True)
        self.assertTrue(any(c[0] == 'nix' for c in calls))
        self.assertFalse(any('--execute' in c for c in calls))

    def test_installer_keeps_system_transfer_visible_at_later_stages_and_result(self):
        for summary in ("0 B · всички store paths вече са налични.",
                        "42 store paths · 26.1 MiB (gzip) · 5.2 s."):
            with self.subTest(summary=summary):
                receipt = "Трансфер на системата · " + summary
                calls = self.simulate([True, True, False], typed='/dev/disk/by-id/ata-EXAMPLE',
                                      dashboard=True, transfer_receipt=receipt)
                self.assertTrue(any('--dashboard-progress' in command for command in calls))
                self.assertIn('Прехвърляне към SSD · 5.0 MiB/s', self.statuses)
                self.assertIn('Инсталиране на bootloader-а…\n' + receipt, self.statuses)
                self.assertIn(receipt, self.details)

    def test_resume_never_loses_resume_flag_and_reboot_is_optional(self):
        calls=self.simulate([True,True,False],typed='/dev/disk/by-id/ata-EXAMPLE')
        saved = (self.destination / 'machine.toml').read_text()
        self.assertIn('unfree_firmware = true', saved)
        self.assertIn('microsoft_core = true', saved)
        execute=[c for c in calls if '--execute' in c]
        self.assertEqual(len(execute),1)
        self.assertIn('--resume',execute[0])
        self.assertNotIn('--reboot',execute[0])
        self.assertFalse(any('systemctl reboot' in c[-1] for c in calls))

    def test_reboot_request_follows_successful_install(self):
        calls = self.simulate([True, True, True], typed='/dev/disk/by-id/ata-EXAMPLE')
        install = next(i for i, c in enumerate(calls) if '--execute' in c)
        reboot = next(i for i, c in enumerate(calls) if 'systemctl reboot' in c[-1])
        self.assertGreater(reboot, install)
        self.assertIn('Заявката за рестарт е приета', self.details)

    def test_interrupted_install_checks_disk_state_before_printing_recovery(self):
        for failure, hint, verified in (
            ('transfer', '--prepared', None),
            ('mounted', '--resume', True),
            ('unmounted', '--resume', False),
        ):
            with self.subTest(failure=failure), contextlib.redirect_stdout(io.StringIO()) as output:
                calls = self.simulate([True, True, False], typed='/dev/disk/by-id/ata-EXAMPLE',
                                      fresh=True, install_failure=failure)
                self.assertIn(hint, self.details.splitlines()[-1])
                self.assertEqual(any('--resume' in command for command in calls), verified is not None)
                self.assertEqual('Целевият диск е монтиран.' in self.details, verified is True)
                self.assertEqual('Преди продължаване провери дяловете' in self.details, verified is False)
                self.assertFalse(any('systemctl reboot' in c[-1] for c in calls))

class RescueLogin(unittest.TestCase):
    def log_in(self, answers, results):
        """Run log_in against a stand-in for ssh which asks the real askpass helper."""
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.received, self.notices = [], []
        outcomes = iter(results)
        real_run = subprocess.run

        def ssh(command, *, env, stdin, stderr):
            self.assertNotIn('rescue-only-secret', ' '.join(command) + ' '.join(env.values()))
            self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'force')
            self.assertEqual(stdin, subprocess.DEVNULL)
            answer = real_run([env['SSH_ASKPASS'], 'prompt'], capture_output=True, text=True, check=True)
            self.received.append(answer.stdout)
            code, message = next(outcomes)
            stderr.write(message)
            return subprocess.CompletedProcess(command, code)

        menus = rescue.TerminalMenus(None, 'Първа инсталация')
        values = iter(answers)

        def password(*args, **kwargs):
            self.notices.append(menus.details)
            return SimpleNamespace(ask=lambda: next(values))

        with patch.object(menus, 'password', side_effect=password), \
                patch.object(menus, 'operation', side_effect=lambda title: contextlib.nullcontext()), \
                patch.object(rescue.subprocess, 'run', side_effect=ssh):
            try:
                rescue.log_in(menus, ['ssh'], Path(private.name))
            finally:
                self.assertFalse((Path(private.name) / 'askpass.sock').exists())

    def test_wrong_password_is_reported_and_asked_again(self):
        self.log_in(['wrong', 'rescue-only-secret'], [(255, 'Permission denied (password).'), (0, '')])
        self.assertEqual(self.received, ['wrong\n', 'rescue-only-secret\n'])
        self.assertIn('не е приета', self.notices[1])

    def test_network_failure_is_not_reported_as_wrong_password(self):
        with self.assertRaisesRegex(rescue.PreparationError, 'Connection timed out'):
            self.log_in(['rescue-only-secret'], [(255, 'ssh: connect: Connection timed out')])
        with self.assertRaisesRegex(rescue.PreparationError, 'ssh_askpass'):
            self.log_in(['rescue-only-secret'],
                        [(255, 'ssh_askpass: exec(helper): Permission denied\nPermission denied (password).')])

    def test_three_rejections_and_escape_stop(self):
        with self.assertRaisesRegex(rescue.PreparationError, 'три пъти'):
            self.log_in(['a', 'b', 'c'], [(255, 'Permission denied')] * 3)
        with self.assertRaises(Cancelled):
            self.log_in([None], [])


if __name__=='__main__':
    unittest.main()
