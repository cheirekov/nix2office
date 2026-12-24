"""Interactive recovery: draft defaults, immediate field checks, password retry."""
import contextlib
import copy
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import questionary
from nix2office.config import DEFAULTS
from nix2office.draft import Menus, load
from nix2office.remote_support import choose
from nix2office.deployment import prompt_password


class FakeQuestion:
    def __init__(self, value): self.value=value
    def ask(self): return self.value


class FakeQ:
    Choice=questionary.Choice
    def __init__(self): self.prompts=[];self.values=[];self.overrides={}
    def make(self,message,*args,**kwargs):
        self.prompts.append((message,kwargs))
        values=self.overrides.get(message,self.values)
        return FakeQuestion(values.pop(0) if values else kwargs.get('default'))
    text=confirm=select=make
    def checkbox(self,message,*args,**kwargs):
        kwargs.setdefault('default',[c.value for c in kwargs.get('choices',[]) if c.checked])
        return self.make(message,*args,**kwargs)


class RecoveryTests(unittest.TestCase):
    def test_sectioned_office_requires_access_and_skips_optional_questions(self):
        from types import SimpleNamespace
        from nix2office.hardware import parse_probe
        from nix2office.wizard import wizard
        from tests.test_assistant import inventory_text

        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / ".deployment"
            args = SimpleNamespace(output=dest, target="rescue", hardware_json=None,
                                   generate_passwords=False)
            inventory = parse_probe(inventory_text())
            q = FakeQ()
            q.overrides = {
                "Да включа SSH за admin само с публичен ключ?": [False],
                "SSH ще е изключен. Продължавам без отдалечен SSH достъп?": [True],
                "Да запазя конфигурацията и да подготвя build? Изтриването се потвърждава отделно.": [True],
            }
            with patch.dict("sys.modules", questionary=q), contextlib.redirect_stdout(io.StringIO()), \
                 patch("nix2office.wizard.choose_section", side_effect=["review", "access", "review"]) as navigate:
                machine, _, _, _ = wizard(args, sectioned=True, inventory=inventory)
            self.assertEqual(machine["apps"]["browser"], "firefox-esr")
            self.assertEqual(machine["apps"]["packages"], [])
            self.assertIn("администраторски достъп", navigate.call_args_list[1].args[1])
            self.assertNotIn("connections", [s.key for s in navigate.call_args.args[2]])
            prompts = dict(q.prompts)
            self.assertNotIn("Браузър по подразбиране:", prompts)
            self.assertNotIn("Microsoft Core Fonts — Times New Roman, Arial и др. (unfree, със собствен лиценз)?", prompts)
            self.assertFalse(dest.exists())

    def test_sectioned_install_reviews_added_package_and_build_pin(self):
        from types import SimpleNamespace
        from nix2office.hardware import parse_probe
        from nix2office.wizard import installation_report, wizard
        from tests.test_assistant import inventory_text

        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / ".deployment"
            nixpkgs = "github:NixOS/nixpkgs/" + "d" * 40
            args = SimpleNamespace(output=dest, target="rescue", hardware_json=None,
                                   generate_passwords=False, nixpkgs=nixpkgs)
            source = "github:cheirekov/nix2office/" + "a" * 40
            selected = "github:cheirekov/nix2office/" + "b" * 40
            craft_pin = {"version": "0.30.0", "hash": "sha256-QPcY8CI4gCCRdVnRr+Au1VKAe+ECGDMZQieIXwLGoh8="}
            q = FakeQ()
            q.overrides = {
                "Да включа SSH за admin само с публичен ключ?": [False],
                "SSH ще е изключен. Продължавам без отдалечен SSH достъп?": [True],
                "Име на пакет или задача": ["mousepad"],
                "Отбележи пакетите, които да останат в избора": [[("mousepad", "packages")]],
                "Ревизия на Nix2office · 40 знака": ["b" * 40],
                "Да запазя конфигурацията и да подготвя build? Изтриването се потвърждава отделно.": [True],
            }
            with patch.dict("sys.modules", questionary=q), contextlib.redirect_stdout(io.StringIO()), \
                 patch("nix2office.wizard.choose_section", side_effect=["system", "custom", "access", "programs", "files", "review"]), \
                 patch("nix2office.wizard.Revision.base", "nixos-26.11 · example"), \
                 patch("nix2office.wizard.Revision.label", "2026-12-20 (bbbbbbbbbbbb)"), \
                 patch("nix2office.wizard.supports_packages", return_value=True) as adapter, \
                 patch("nix2office.editors.choose_section", side_effect=["catalog", None]), \
                 patch("nix2office.wizard.revision_report", return_value="example versions") as report, \
                 patch("nix2office.wizard.edit_files", side_effect=lambda machine, _: machine["apps"]["extra"].append("drivecraft")), \
                 patch("nix2office.wizard.check_updates", return_value=({"drivecraft": craft_pin}, ["DriveCraft update"])), \
                 patch("nix2office.software.SoftwareCatalog.check_packages"), \
                 patch("nix2office.software.supports_unfree", return_value=True), \
                 patch("nix2office.software.choose_section", side_effect=["search", "done"]), \
                 patch("nix2office.software.SoftwareCatalog.search",
                       autospec=True, return_value=[("mousepad", "Mousepad", "packages")]) as search:
                machine, _, _, selected_source = wizard(args, source=source, sectioned=True,
                                       inventory=parse_probe(inventory_text()))
            self.assertEqual(machine["apps"]["packages"], ["mousepad"])
            self.assertEqual(machine["apps"]["upstream_pins"], {"drivecraft": craft_pin})
            self.assertEqual(report.call_args.args[0].nixpkgs_override, nixpkgs)
            self.assertEqual(selected_source, selected)
            adapter.assert_called_once_with(selected)
            self.assertEqual(search.call_args.args[0].source, selected)
            self.assertEqual(search.call_args.args[0].nixpkgs, nixpkgs)
            self.assertIn(source, installation_report(machine, dest, source))
            self.assertFalse(dest.exists())

    def test_sectioned_thin_uses_draft_and_requires_connection(self):
        from types import SimpleNamespace
        from nix2office.hardware import parse_probe
        from nix2office.wizard import Cancelled, wizard
        from tests.test_assistant import inventory_text

        with tempfile.TemporaryDirectory() as directory:
            args = SimpleNamespace(output=Path(directory) / ".deployment", target="rescue",
                                   hardware_json=None, generate_passwords=False)
            inventory = parse_probe(inventory_text())
            q = FakeQ()
            q.overrides = {
                "Роля на машината:": ["thin"],
                "Име": ["cloud"],
                "HTTPS адрес": ["https://workspace.example.org/"],
                "Да включа SSH за admin само с публичен ключ?": [False],
                "SSH ще е изключен. Продължавам без отдалечен SSH достъп?": [True],
            }
            with patch.dict("sys.modules", questionary=q), contextlib.redirect_stdout(io.StringIO()), \
                 patch("nix2office.thin_client.choose_section", side_effect=["portals:new", "name", "url", "save", "done"]), \
                 patch("nix2office.wizard.choose_section", side_effect=["access", "review", "connections", None]) as navigate:
                with self.assertRaises(Cancelled):
                    wizard(args, sectioned=True, inventory=inventory)
            self.assertIn("отдалечена връзка", navigate.call_args_list[2].args[1])
            self.assertNotIn("programs", [s.key for s in navigate.call_args.args[2]])

            resumed = FakeQ()
            resumed.overrides["Да запазя конфигурацията и да подготвя build? Изтриването се потвърждава отделно."] = [True]
            with patch.dict("sys.modules", questionary=resumed), contextlib.redirect_stdout(io.StringIO()), \
                 patch("nix2office.wizard.choose_section", return_value="review"):
                machine, _, _, _ = wizard(args, sectioned=True, inventory=inventory)
            self.assertEqual(machine["role"], "thin")
            self.assertEqual(machine["thin_client"]["portals"], [{"name": "cloud", "url": "https://workspace.example.org/"}])
            self.assertNotIn("Да включа SSH за admin само с публичен ключ?", dict(resumed.prompts))

    def test_hybrid_uefi_requires_first_rdp_profile_without_efi_cleanup(self):
        from types import SimpleNamespace
        from nix2office.hardware import parse_probe
        from nix2office.wizard import wizard
        from tests.test_assistant import inventory_text

        with tempfile.TemporaryDirectory() as d:
            args = SimpleNamespace(output=Path(d)/'.deployment', target='rescue', hardware_json=None,
                                   ssh_config=None, ssh_socket=None, generate_passwords=False)
            inventory = parse_probe(inventory_text())
            inventory['boot_mode'] = 'uefi'
            q = FakeQ()
            q.overrides = {
                'Роля на машината:': ['hybrid'],
                'RDP 1 · Име на профила (латиница):': ['windows'],
                'RDP 1 · Windows хост (IP или име):': ['192.0.2.22'],
                'RDP 1 · Windows потребител:': ['test-user'],
                'RDP 1 · RemoteApp (пълен път или alias, разделени със запетая; може празно):': [''],
                'Да включа SSH за admin само с публичен ключ?': [False],
                'SSH ще е изключен. Продължавам без отдалечен SSH достъп?': [True],
            }
            with patch.dict('sys.modules', questionary=q), \
                 patch('nix2office.wizard.probe', return_value=inventory), \
                 patch('nix2office.wizard.check_destination', return_value=args.output), \
                 patch('subprocess.run') as external, contextlib.redirect_stdout(io.StringIO()):
                machine, _, _ = wizard(args)
            external.assert_not_called()
            self.assertEqual(machine['boot_mode'], 'uefi')
            self.assertEqual([p['name'] for p in machine['thin_client']['profiles']], ['windows'])
            prompts = dict(q.prompts)
            self.assertNotIn('Добавяне на RDP профил?', prompts)
            self.assertFalse(prompts['Добави още един RDP профил (2)?']['default'])

    def test_full_wizard_defaults_and_checkpoint(self):
        import json
        from types import SimpleNamespace
        from nix2office.wizard import wizard
        from nix2office.hardware import parse_probe
        from tests.test_assistant import inventory_text
        import base64, struct
        kind=b'ssh-ed25519'
        key='ssh-ed25519 '+base64.b64encode(struct.pack('>I',len(kind))+kind+struct.pack('>I',32)+b'a'*32).decode()
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'hardware.json';path.write_text(json.dumps(parse_probe(inventory_text())))
            args=SimpleNamespace(output=Path(d)/'.deployment',target=None,hardware_json=path,generate_passwords=False)
            q=FakeQ()
            boot=__import__('json').loads(path.read_text())['boot_mode']
            q.overrides['Начин на зареждане:']=['uefi' if boot=='bios' else 'bios',boot]
            q.overrides['Да включа SSH за admin само с публичен ключ?']=[False,True]
            q.overrides['SSH ще е изключен. Продължавам без отдалечен SSH достъп?']=[False]
            with patch.dict('sys.modules',questionary=q),patch('nix2office.wizard.choose_public_key',return_value=key),contextlib.redirect_stdout(io.StringIO()):
                m,dest,generated=wizard(args)
            self.assertEqual(m['boot_mode'],boot)
            self.assertEqual(m['user']['name'],DEFAULTS['user']['name'])
            self.assertEqual(m['admin']['network'],'0.0.0.0/0')
            self.assertEqual(m['sharing']['network'],'0.0.0.0/0')
            self.assertFalse(generated)
            files=list((Path(d)/'.nix2office').glob('*.json'))
            self.assertEqual(len(files),1)
            self.assertIn('Име на компютъра:',load(files[0])['answers'])

    def test_kiosk_portal_skips_rdp_questions_and_selects_startup(self):
        from nix2office.thin_client import choose as choose_thin

        m = copy.deepcopy(DEFAULTS)
        m["role"] = "thin"
        q = FakeQ()
        q.values = [["https"], "cloud", "https://workspace.example.org/", False, "auto"]
        choose_thin(m, q, lambda prompt: prompt.ask())
        self.assertEqual(m["thin_client"]["startup_profile"], "cloud")
        self.assertEqual(m["thin_client"]["profiles"], [])
        self.assertEqual(m["thin_client"]["redirect"], [])
        self.assertIn("Добави още един HTTPS портал (2)?", [message for message, _ in q.prompts])
        self.assertNotIn("RDP парола:", [message for message, _ in q.prompts])

    def test_checkpoint_and_recover_defaults_without_reusing_other_target(self):
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d)/'.deployment';q=FakeQ();m=Menus(q,dest,'host-a')
            q.values=['officehost',True,['vlc']]
            m.text('Hostname').ask();m.confirm('Choice').ask()
            m.checkbox('Apps',choices=[q.Choice('VLC',value='vlc')]).ask()
            self.assertEqual(m.path.stat().st_mode & 0o777,0o600)
            self.assertEqual(m.path.parent.stat().st_mode & 0o777,0o700)
            q=FakeQ();q.values=[True];m=Menus(q,dest,'host-a')
            self.assertEqual(m.text('Hostname',default='old').ask(),'officehost')
            self.assertTrue(m.confirm('Choice',default=False).ask())
            m.checkbox('Apps',choices=[q.Choice('VLC',value='vlc'),q.Choice('Gimp',value='gimp')])
            self.assertTrue(q.prompts[-1][1]['choices'][0].checked)
            self.assertFalse(q.prompts[-1][1]['choices'][1].checked)
            other=Menus(FakeQ(),dest,'host-b')
            self.assertEqual(other.answers,{})

    def test_cancel_preserves_previous_answers_and_stale_choices_not_restored(self):
        with tempfile.TemporaryDirectory() as d:
            q=FakeQ();m=Menus(q,Path(d)/'.deployment','host');q.values=['removed',None]
            m.select('Disk',choices=['removed']).ask();m.text('Other').ask()
            self.assertNotIn('Other',load(m.path)['answers'])
            q=FakeQ();q.values=[True];m=Menus(q,Path(d)/'.deployment','host')
            self.assertEqual(m.select('Disk',choices=['present'],default='present').ask(),'present')

    def test_cancel_at_resume_prompt_stops_and_nested_output_is_supported(self):
        with tempfile.TemporaryDirectory() as d:
            q=FakeQ();m=Menus(q,Path(d)/'nested'/'.deployment','host')
            q.values=['example'];m.text('Hostname').ask()
            q=FakeQ();q.values=[None]
            with self.assertRaises(KeyboardInterrupt):
                Menus(q,Path(d)/'nested'/'.deployment','host')

    def test_rustdesk_fields_validated_when_asked(self):
        q=FakeQ();q.values=['unattended','example.org','example.org','A'*43+'=']
        m=copy.deepcopy(DEFAULTS);choose(m,q,lambda prompt:prompt.ask())
        validators=[k['validate'] for _,k in q.prompts if 'validate' in k]
        self.assertEqual(len(validators),4)
        self.assertIsNot(validators[2](''),True)
        self.assertIsNot(validators[2]('bad'),True)
        self.assertIs(validators[2]('A'*43+'='),True)
        self.assertIsNot(validators[0]('host; command'),True)
        self.assertIsNot(validators[3]('not-a-cidr'),True)
        self.assertIs(validators[3](''),True)
        self.assertIs(validators[3]('172.16.16.0/24'),True)

    def test_short_and_mismatched_password_retries_locally_without_logging_secret(self):
        secret='VALID_TEST_PASSWORD'
        with patch('nix2office.deployment.os.isatty',return_value=True),patch('nix2office.deployment.getpass.getpass',side_effect=['short','short',secret,'different',secret,secret]),contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(prompt_password('RustDesk',12,128),secret)
        self.assertNotIn(secret,output.getvalue())
        self.assertIn('Опитай отново',output.getvalue())
