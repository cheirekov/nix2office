"""nixagent settings and access files; no network or Nix evaluation."""
import base64
import json
from pathlib import Path
import re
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
CREDENTIAL = "hidden" + "A" * 37 + "="
NETWORK = {"name": "n", "address": "10.199.0.2", "hub": "10.199.0.1:7443", "local": "127.0.0.1:17443",
           "peers": ["tcp://hub:11020"]}
VALUE = f"ENC[AES256_GCM,data:eA==,iv:{'e' * 43}=,tag:{'g' * 22}==,type:str]"
CACHE_KEY = f"cache-1:{'A' * 43}="
RECIPIENT = "age1" + "q" * 58
KEY = base64.b64encode(b"age-encryption.org/v1\n-> X25519 " + b"A" * 43 + b"\n" + b"B" * 43 + b"\n--- " + b"C" * 43 + b"\n" + b"D" * 64).decode()
ARMOR = [KEY[i:i + 64] for i in range(0, len(KEY), 64)]
ENTRY = "        - enc: |\n" + "".join(f"            {line}\n" for line in (
    "-----BEGIN AGE ENCRYPTED FILE-----", *ARMOR, "-----END AGE ENCRYPTED FILE-----")) + f"          recipient: {RECIPIENT}\n"
ENCRYPTED = (f"invite: {VALUE}\nnetwork-secret: {VALUE}\nsops:\n    age:\n{ENTRY}{ENTRY}"
             f"    lastmodified: \"2026-12-28T10:00:00Z\"\n    mac: {VALUE}\n    unencrypted_suffix: _unencrypted\n    version: 3.13.3\n")



JOIN_PROFILE = {"v": 1, "name": "", "mode": "report", "network": NETWORK | {"address": ""}}


def join_code(network="n"):
    code = {"v": 1, "code": "abcd1234", "secret": "hidden", "trust": {}}
    if network:
        code["network"] = {"name": network, "credential": CREDENTIAL}
    return "nixagentjoin1." + base64.urlsafe_b64encode(json.dumps(code).encode()).decode().rstrip("=")


def join_pack(directory, code, profile=JOIN_PROFILE):
    (directory / agent.PROFILE).write_text(json.dumps(profile))
    (directory / agent.JOIN).write_text(code + "\n")


def tools(*args, **kwargs):
    """Stands in for age-keygen, sops and git."""
    out = {"age-keygen": RECIPIENT, "sops": json.dumps({"invite": INVITE, "network-secret": CREDENTIAL})}.get(args[0], "")
    return subprocess.CompletedProcess(args, 0, stdout=out)


def pack(directory, profile=None, secret=None):
    (directory / agent.PROFILE).write_text(json.dumps(profile or {"v": 1, "name": "pc1", "mode": "apply", "network": NETWORK}))
    (directory / agent.SECRETS).write_text(json.dumps(secret or {"invite": INVITE, "network-secret": CREDENTIAL}))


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

    def test_connections_are_written_only_when_allowed(self):
        machine = create()
        machine["agent"]["mode"] = "report"
        text = dump_machine(machine)
        # An older revision rejects the key.
        self.assertNotIn("connections", text)
        self.assertNotIn("connections", render_machine(text, {"agent": {"connections": False}}))
        allowed = render_machine(text, {"agent": {"connections": True}})
        self.assertIs(validate_machine(tomllib.loads(allowed))["agent"]["connections"], True)
        self.assertIn("connections = true", dump_machine(validate_machine(tomllib.loads(allowed))))
        self.assertNotIn("connections", render_machine(allowed, {"agent": {"connections": False}}))
        machine["agent"]["connections"] = "yes"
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
            self.assertEqual(secret["network-secret"], CREDENTIAL)
            pack(directory, secret={"invite": INVITE})
            self.assertIn("различни", agent.pack_check(name))
            for nested in ({"password_unencrypted": "hidden"}, ["hidden"], 5, "", "hidden"):
                pack(directory, secret={"invite": INVITE, "network-secret": nested})
                self.assertIsNot(agent.pack_check(name), True)
            # SOPS keeps the order, and check_saved knows only one.
            pack(directory, secret={"network-secret": CREDENTIAL, "invite": INVITE})
            self.assertEqual(list(agent.load_pack(name)[1]), ["invite", "network-secret"])
            pack(directory, secret={"invite": "very-secret", "network-secret": CREDENTIAL})
            self.assertNotIn("very-secret", agent.pack_check(name))

    def test_join_code_is_shared_and_checked(self):
        with TemporaryDirectory() as name:
            directory = Path(name)
            join_pack(directory, join_code())
            profile, secret = agent.load_pack(name)
            self.assertEqual(secret, {"join": join_code()})
            self.assertEqual((profile["name"], profile["network"]["address"]), ("", ""))
            self.assertNotIn("mode", profile)
            # The profile decides, so a leftover file of pack changes nothing.
            (directory / agent.SECRETS).write_text(json.dumps({"invite": INVITE}))
            self.assertEqual(list(agent.load_pack(name)[1]), ["join"])
            for code in (join_code("other"), join_code(None), "nixagentjoin1.hidden", "nixagentjoin1.", "hidden", INVITE,
                         join_code() + " hidden", join_code() + "\nhidden"):
                join_pack(directory, code)
                message = agent.pack_check(name)
                self.assertIsInstance(message, str, code)
                self.assertNotIn("hidden", message)
            for profile in (JOIN_PROFILE | {"network": NETWORK}, JOIN_PROFILE | {"name": "pc1"},
                            {key: value for key, value in JOIN_PROFILE.items() if key != "name"}):
                join_pack(directory, join_code(), profile)
                self.assertIsInstance(agent.pack_check(name), str)
            join_pack(directory, join_code(None), {"v": 1, "name": "", "mode": "report"})
            self.assertIs(agent.pack_check(name), True)
            (directory / agent.JOIN).unlink()
            self.assertIn("join-code", agent.pack_check(name))
        with self.assertRaises(ConfigError):
            agent.check_pair(JOIN_PROFILE, {"invite": INVITE, "network-secret": CREDENTIAL})
        with self.assertRaises(ConfigError):
            agent.check_secret({"join": join_code(), "invite": INVITE})

    def test_repeated_keys_are_refused(self):
        with TemporaryDirectory() as name:
            directory = Path(name)
            for file, first in ((agent.PROFILE, '"v": 1'), (agent.SECRETS, f'"invite": "{INVITE}"')):
                pack(directory)
                text = (directory / file).read_text()
                (directory / file).write_text("{" + first + ", " + text[1:])
                self.assertIsNot(agent.pack_check(name), True)
            pack(directory)
            (directory / agent.ENCRYPTED).write_text(ENCRYPTED)
            agent.check_saved(directory, tools)
            text = (directory / agent.PROFILE).read_text()
            (directory / agent.PROFILE).write_text('{"cache": {"url": "https://u:hidden@c"}, "cache": {}, ' + text[1:])
            with self.assertRaises(ConfigError) as raised:
                agent.check_saved(directory, tools)
            self.assertNotIn("hidden", str(raised.exception))

    def test_import_encrypts_only_the_secret_and_happens_once(self):
        with TemporaryDirectory() as source, TemporaryDirectory() as target:
            pack(Path(source))
            dest = Path(target)
            machine = create()
            machine["agent"]["mode"] = "report"
            encrypt = lambda dest, name, values, check: (dest / name).write_text(ENCRYPTED)
            with patch.object(deployment, "_write_secret", side_effect=encrypt) as write, \
                    patch.object(deployment, "run", side_effect=tools), \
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
                         "# hidden\n" + ENCRYPTED, ENCRYPTED.replace(VALUE, "hidden", 1),
                         # A line added between, inside or at the end of the age blocks.
                         ENCRYPTED.replace(ENTRY, ENTRY + "            hidden\n", 1),
                         ENCRYPTED.replace(ARMOR[1], ARMOR[1] + "\n            hidden", 1),
                         ENCRYPTED.replace(ARMOR[1], ARMOR[1] + "\n            " + "hidden00" * 8, 1),
                         ENCRYPTED.replace(ARMOR[-1], ARMOR[-1] + "\n            hidden00", 1)):
                (dest / agent.ENCRYPTED).write_text(text)
                with patch.object(deployment, "run", side_effect=tools) as run, self.assertRaises(ConfigError) as raised:
                    deployment.prepare_agent(machine, dest)
                self.assertNotIn("git", [call.args[0] for call in run.call_args_list])
                self.assertNotIn("hidden", str(raised.exception))

    def test_public_profile_has_no_credentials(self):
        for url in ("https://user:hidden@cache", "https://cache?token=hidden", "s3://b?endpoint=hidden%3Ap%40h",
                    "s3://b?endpoint=a&endpoint=hidden", "hidden", None,
                    "https://cache/hidden0123456789abcdef0123456789", "https://cache/hidden%3Ap", "https://cache/token=hidden",
                    "https://cache/#hidden", "https://cache/a\nhidden", "https://cache:hidden", "https://cache?region=a&&profile=b", "https://cache?",
                    "https://cache\n", "s3://b?endpoint=https://minio/hidden0123456789abcdef0123456789", "s3://b?profile=hidden0123456789abcdef0123456789"):
            with self.assertRaises(ConfigError) as raised:
                agent.check_profile({"v": 1, "cache": {"url": url, "key": CACHE_KEY}})
            self.assertNotIn("hidden", str(raised.exception))
        for url in ("s3://bucket?region=eu-west-1", "https://cache.example.com:8443/main/~x/", "http://[fd00::1]:5000", "s3://b?endpoint=https://minio.lan:9000"):
            agent.check_profile({"v": 1, "cache": {"url": url, "key": CACHE_KEY}})
        for key in ("hidden", {"password": "hidden"}, None, CACHE_KEY + "x"):
            with self.assertRaises(ConfigError):
                agent.check_profile({"v": 1, "cache": {"url": "https://cache", "key": key}})
        for extra in ({"name": {"a": "hidden"}}, {"mode": "hidden"}, {"network": NETWORK | {"hub": "hidden"}},
                      {"network": NETWORK | {"name": ["hidden"]}}, {"network": NETWORK | {"peers": []}}, {"network": {}}, {"cache": {}}):
            with self.assertRaises(ConfigError):
                agent.check_profile({"v": 1, **extra})
        agent.check_profile({"v": 1, "network": NETWORK | {"peers": ["tcp://hub.example.com.:1", "wss://[fd00::1]:443"]}})
        for peer in ("tcp://u:p@hub:1", "tcp://hub:1?token=x", "tcp://hub:hidden:1", "tcp://hub", 5):
            with self.assertRaises(ConfigError):
                agent.check_profile({"v": 1, "network": NETWORK | {"peers": [peer]}})

    def test_notice_sources(self):
        relay = "nostr+wss://relay.example.com/" + "a" * 64
        agent.check_profile({"v": 1, "notices": []})
        agent.check_profile({"v": 1, "notices": ["https://example.com/nixagent/notice.json", relay]})
        for notices in ("https://example.com/n", ["http://example.com/n"], ["https://u:hidden@example.com/n"],
                        ["https://example.com/n?token=hidden"], ["https://example.com"], [relay + "hidden"], [5], [relay] * 9):
            with self.assertRaises(ConfigError) as raised:
                agent.check_profile({"v": 1, "notices": notices})
            self.assertNotIn("hidden", str(raised.exception))

    def test_real_sops_output_is_accepted(self):
        if not (shutil.which("sops") and shutil.which("age-keygen")):
            self.skipTest("sops is not available")
        with TemporaryDirectory() as name:
            dest = Path(name)
            (dest / "keys").mkdir()
            classic = ["-pq=false"] if "-pq" in subprocess.run(["age-keygen", "--help"], capture_output=True, text=True).stderr else []
            subprocess.run(["git", "init", "-q", name], check=True)
            for options in (classic, []):
                for key in ("host", "operator"):
                    (dest / "keys" / f"{key}.age").unlink(missing_ok=True)
                    subprocess.run(["age-keygen", *options, "-o", str(dest / "keys" / f"{key}.age")], check=True, capture_output=True)
                # A real join code is about 1300 characters and must stay on one line.
                long = join_code().split(".")[1]
                code = json.loads(base64.urlsafe_b64decode(long + "=" * (-len(long) % 4)))
                code["trust"] = {"hub": "x" * 900}
                code = "nixagentjoin1." + base64.urlsafe_b64encode(json.dumps(code).encode()).decode().rstrip("=")
                join_pack(dest, code)
                deployment._write_secret(dest, agent.ENCRYPTED, {"join": code}, agent.check_encrypted)
                agent.check_saved(dest, deployment.run)
                self.assertNotIn(code[14:40], (dest / agent.ENCRYPTED).read_text())
                (dest / agent.PROFILE).write_text(json.dumps(JOIN_PROFILE | {"name": "pc1", "network": NETWORK}))
                with self.assertRaises(ConfigError):
                    agent.check_saved(dest, deployment.run)
                pack(dest)
                deployment._write_secret(dest, agent.ENCRYPTED, {"invite": INVITE, "network-secret": CREDENTIAL})
                agent.check_saved(dest, deployment.run)
                text = (dest / agent.ENCRYPTED).read_text()
                recipients = re.findall(r"recipient: (\S+)", text)
                self.assertTrue(agent.sops_file(text, recipients))
                lines = text.splitlines(keepends=True)
                for number in range(len(lines) + 1):
                    for added in ("            hidden\n", "            " + "hidden00" * 8 + "\n", "    version: 1.2.3\n"):
                        self.assertFalse(agent.sops_file("".join(lines[:number] + [added] + lines[number:]), recipients), number)
                for place in ("data:", "iv:", "tag:", "recipient: age1", "mac: ENC[AES256_GCM,data:"):
                    for added in ("plainsecret", "plainsecret00000"):
                        (dest / agent.ENCRYPTED).write_text(text.replace(place, place + added, 1))
                        with self.assertRaises((ConfigError, deployment.PreparationError), msg=place):
                            agent.check_saved(dest, deployment.run)
                # Damage in the block of either key is found, although the other key still decrypts.
                for block in re.findall(r"BEGIN AGE ENCRYPTED FILE-----\n(.*?) +-----END", text, re.DOTALL):
                    line = block.splitlines()[-2]
                    (dest / agent.ENCRYPTED).write_text(text.replace(line, line[:-12] + "plainsecret0", 1))
                    with self.assertRaises((ConfigError, deployment.PreparationError)):
                        agent.check_saved(dest, deployment.run)
                # A foreign SOPS configuration may leave the values readable.
                rules = dest / "rules.yaml"
                rules.write_text('creation_rules: [{unencrypted_regex: "^(invite|network-secret)$"}]')
                (dest / agent.ENCRYPTED).unlink()
                with patch.dict(deployment.os.environ, SOPS_CONFIG=str(rules)), self.assertRaises(ConfigError):
                    deployment._write_secret(dest, agent.ENCRYPTED, {"invite": INVITE, "network-secret": CREDENTIAL}, agent.check_encrypted)
                self.assertFalse((dest / agent.ENCRYPTED).exists())
                entry = text[text.index("        - "):text.index("        - ", text.index("        - ") + 5)]
                self.assertFalse(agent.sops_file(text.replace(entry, entry * 2, 1), recipients))


if __name__ == "__main__":
    unittest.main()
