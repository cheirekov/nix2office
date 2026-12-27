"""nixagent settings and access files; no network or Nix evaluation."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))

from tests.test_easytier import create
from nix2office import agent, deployment, software
from nix2office.config import ConfigError, dump_machine, validate_machine
from nix2office.maintenance import render_machine


INVITE = "nixagent1.c2VjcmV0"
ENCRYPTED = "invite: ENC[AES256_GCM,data:x,type:str]\nnetwork-secret: ENC[AES256_GCM,data:y,type:str]\nsops:\n    mac: ENC[AES256_GCM,data:z,type:str]\n"


def pack(directory, profile=None, secret=None):
    network = {"name": "n", "address": "10.199.0.2", "hub": "10.199.0.1:7443", "local": "127.0.0.1:17443",
               "peers": ["tcp://hub:11020"]}
    (directory / agent.PROFILE).write_text(json.dumps(profile or {"v": 1, "name": "pc1", "mode": "apply", "network": network}))
    (directory / agent.SECRETS).write_text(json.dumps(secret or {"invite": INVITE, "network-secret": "hidden"}))


class AgentTests(unittest.TestCase):
    def test_section_is_written_only_when_enabled(self):
        machine = create()
        self.assertNotIn("[agent]", dump_machine(machine))
        saved = render_machine(dump_machine(machine), {"agent": {"mode": "report"}})
        self.assertEqual(validate_machine(tomllib.loads(saved))["agent"]["mode"], "report")
        # Regenerating the deployment keeps the agent.
        self.assertIn('mode = "report"', dump_machine(validate_machine(tomllib.loads(saved))))
        # Switching it off leaves nothing that an older revision would reject.
        self.assertNotIn("agent", render_machine(saved, {"agent": {"mode": "off"}}))
        machine["agent"]["mode"] = "always"
        with self.assertRaises(ConfigError):
            validate_machine(machine)

    def test_older_revision_is_refused(self):
        with patch.object(software, "nix_json", return_value=False) as evaluate:
            software.require_agent_support("github:x/y/z", "off")
            evaluate.assert_not_called()
            with self.assertRaisesRegex(ConfigError, "би го премахнала"):
                software.require_agent_support("github:x/y/z", "report")

    def test_pack_is_checked_without_repeating_secrets(self):
        with TemporaryDirectory() as name:
            directory = Path(name)
            self.assertIsNot(agent.pack_check(name), True)
            pack(directory)
            profile, secret = agent.load_pack(name)
            self.assertNotIn("mode", profile)
            self.assertEqual(secret["network-secret"], "hidden")
            pack(directory, secret={"invite": INVITE})
            self.assertIn("различни", agent.pack_check(name))
            pack(directory, secret={"invite": "very-secret", "network-secret": "hidden"})
            self.assertNotIn("very-secret", agent.pack_check(name))

    def test_import_encrypts_only_the_secret_and_happens_once(self):
        with TemporaryDirectory() as source, TemporaryDirectory() as target:
            pack(Path(source))
            dest = Path(target)
            machine = create()
            machine["agent"]["mode"] = "report"
            encrypt = lambda dest, name, values: (dest / name).write_text(ENCRYPTED)
            with patch.object(deployment, "_write_secret", side_effect=encrypt) as write, \
                    patch.object(deployment, "run"), \
                    patch.object(deployment.os, "isatty", return_value=True), \
                    patch("builtins.input", return_value=source) as ask:
                deployment.prepare_agent(machine, dest)
                deployment.prepare_agent(machine, dest)
            ask.assert_called_once()
            write.assert_called_once()
            public = (dest / agent.PROFILE).read_text()
            self.assertNotIn("hidden", public)
            self.assertNotIn(INVITE, public)

    def test_readable_secret_is_refused_before_git(self):
        with TemporaryDirectory() as name:
            dest = Path(name)
            pack(dest)
            machine = create()
            machine["agent"]["mode"] = "report"
            for text in ("invite: hidden\n", ENCRYPTED + "network-secret: hidden\n", ENCRYPTED + "---\ninvite: hidden\n",
                         ENCRYPTED + "    network-secret: hidden\n",
                         "# hidden\n" + ENCRYPTED, ENCRYPTED.replace("ENC[AES256_GCM,data:x,type:str]", "hidden")):
                (dest / agent.ENCRYPTED).write_text(text)
                with patch.object(deployment, "run") as run, self.assertRaises(ConfigError) as raised:
                    deployment.prepare_agent(machine, dest)
                run.assert_not_called()
                self.assertNotIn("hidden", str(raised.exception))

    def test_public_profile_has_no_credentials(self):
        for url in ("https://user:hidden@cache", "https://cache?token=hidden", "s3://b?endpoint=hidden%3Ap%40h",
                    "s3://b?endpoint=a&endpoint=hidden", "hidden", None):
            with self.assertRaises(ConfigError) as raised:
                agent.check_profile({"v": 1, "cache": {"url": url, "key": "k"}})
            self.assertNotIn("hidden", str(raised.exception))
        agent.check_profile({"v": 1, "cache": {"url": "s3://bucket?region=eu-west-1", "key": "k"}})
        for peer in ("tcp://u:p@hub:1", "tcp://hub:1?token=x"):
            with self.assertRaises(ConfigError):
                agent.check_profile({"v": 1, "network": {"peers": [peer]}})

    def test_real_sops_output_is_accepted(self):
        if not (shutil.which("sops") and shutil.which("age-keygen")):
            self.skipTest("sops is not available")
        with TemporaryDirectory() as name:
            dest = Path(name)
            (dest / "keys").mkdir()
            for key in ("host", "operator"):
                subprocess.run(["age-keygen", "-o", str(dest / "keys" / f"{key}.age")], check=True, capture_output=True)
            pack(dest)
            subprocess.run(["git", "init", "-q", name], check=True)
            deployment._write_secret(dest, agent.ENCRYPTED, {"invite": INVITE, "network-secret": "hidden"})
            agent.check_saved(dest)


if __name__ == "__main__":
    unittest.main()
