"""Access files of the nixagent service; the invitation and network secret go to SOPS."""
import base64
import json
import os
from pathlib import Path
import re

from .config import ConfigError


PROFILE = "nixagent.json"
SECRETS = "nixagent-secret.json"
JOIN = "nixagent-join"
ENCRYPTED = "nixagent.yaml"


def configured(deployment):
    return (deployment / PROFILE).is_file() and (deployment / ENCRYPTED).is_file()


B64 = r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{4}|[A-Za-z0-9+/]{3}=|[A-Za-z0-9+/]{2}==)"
VALUE = rf"ENC\[AES256_GCM,data:{B64},iv:[A-Za-z0-9+/]{{43}}=,tag:[A-Za-z0-9+/]{{22}}==,type:str\]"
ARMOR = r" +-----BEGIN AGE ENCRYPTED FILE-----\n((?: +[A-Za-z0-9+/=]+\n)+) +-----END AGE ENCRYPTED FILE-----\n"
RECIPIENT = r"recipient: (age1[a-z0-9]+)\n"
AGE_ENTRY = rf"        - (?:enc: \|\n{ARMOR}          {RECIPIENT}|{RECIPIENT}          enc: \|\n{ARMOR})"
# The whole file as SOPS writes it for age recipients, in its own order.
SOPS_FILE = re.compile(
    rf"(?:join: {VALUE}\n|invite: {VALUE}\n(?:network-secret: {VALUE}\n)?)sops:\n    age:\n((?:{AGE_ENTRY})+)"
    rf"    lastmodified: \"[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9:]{{8}}Z\"\n    mac: {VALUE}\n"
    r"    unencrypted_suffix: _unencrypted\n    version: [0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\n")
# One stanza, classic or post-quantum, and the 32-byte data key. The exact length leaves
# no room for an added line.
AGE_KEY = re.compile(
    rb"age-encryption\.org/v1\n-> (?:X25519 [A-Za-z0-9+/]{43}|mlkem768x25519 [A-Za-z0-9+/]{1494})\n"
    rb"[A-Za-z0-9+/]{43}\n--- [A-Za-z0-9+/]{43}\n.{64}", re.DOTALL)


def sops_file(text, recipients):
    """True only for the exact text of a SOPS file for these recipients."""
    match = SOPS_FILE.fullmatch(text)
    if not match or re.findall(RECIPIENT, match[1]) != list(recipients):
        return False
    for block in re.findall(ARMOR, match[1]):
        try:
            if not AGE_KEY.fullmatch(base64.b64decode("".join(block.split()), validate=True)):
                return False
        except ValueError:
            return False
    return True


def read_json(path):
    """A repeated key would hide its first value from every check."""
    def unique(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("repeated key")
        return dict(pairs)
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


# The same expressions are in nixagent, internal/hub/network.go.
HOST = r"(?:[A-Za-z0-9_-]{1,63}(?:\.[A-Za-z0-9_-]{1,63})*\.?|\[[0-9A-Fa-f:]{2,39}\])(?::[0-9]{1,5})?"
PARAM = rf"(?:(?:region|scheme|profile|priority)=[A-Za-z0-9._-]{{1,24}}|endpoint=(?:https?://)?{HOST})"
CACHE_URL = rf"(?:https?|s3)://{HOST}(?:/[A-Za-z0-9._~-]{{1,24}})*/?(?:\?{PARAM}(?:&{PARAM})*)?"
CACHE_KEY = r"[A-Za-z0-9._-]{1,64}:[A-Za-z0-9+/]{43}="
IPV4 = r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}"
PUBLIC = {"name": r"[a-z0-9][a-z0-9-]{0,62}", "mode": "report|stage|apply"}
NETWORK = {"name": r"[a-z0-9-]{1,40}", "address": IPV4, "hub": rf"{IPV4}:[0-9]{{1,5}}", "local": r"127\.0\.0\.1:[0-9]{1,5}"}
# The same expression is in nixagent, internal/proto/notice.go.
SOURCE = rf"(?:https://{HOST}(?:/[A-Za-z0-9._~-]+)+/?|nostr\+wss://{HOST}/[0-9a-f]{{64}})"
# Files from join-code have no name and address. The machine gets them after approval.
JOIN_PUBLIC = PUBLIC | {"name": ""}
JOIN_NETWORK = NETWORK | {"address": ""}
JOIN_CODE = r"nixagentjoin1\.[A-Za-z0-9_-]+"
SECRET = {"invite": r"nixagent1\.[A-Za-z0-9_-]+", "network-secret": r"[A-Za-z0-9+/]{43}="}


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def joins(profile):
    """True for the profile of join-code, which several machines share. agent.nix has the same rule."""
    return profile.get("name") == ""


def public_url(value):
    """A long part of the path is refused, because some caches put an access token there."""
    if not matches(CACHE_URL, value):
        return False
    names = [item.partition("=")[0] for item in value.partition("?")[2].split("&")]
    return len(names) == len(set(names))


def check_profile(profile):
    if not isinstance(profile, dict) or type(profile.get("v")) is not int or profile["v"] != 1:
        raise ConfigError("Неподдържана версия на файловете от nixagentctl.")
    network, cache = profile.get("network", {}), profile.get("cache", {})
    if (set(profile) - {"v", "name", "mode", "network", "cache", "notices"} or not isinstance(network, dict)
            or not isinstance(cache, dict) or set(network) - {"name", "address", "hub", "local", "peers"}
            or set(cache) - {"url", "key"} or "network" in profile and set(network) != {*NETWORK, "peers"}
            or "cache" in profile and set(cache) != {"url", "key"}):
        raise ConfigError(f"Непознато или липсващо поле в {PROFILE}.")
    shared = joins(profile)
    for values, patterns in ((profile, JOIN_PUBLIC if shared else PUBLIC), (network, JOIN_NETWORK if shared else NETWORK)):
        if any(key in values and not matches(pattern, values[key]) for key, pattern in patterns.items()):
            raise ConfigError(f"Неочаквана стойност в {PROFILE}.")
    peers = network.get("peers", [])
    if not isinstance(peers, list) or "network" in profile and not peers or any(not matches(rf"[a-z]{{2,8}}://(?=.*:[0-9]+$){HOST}", peer) for peer in peers):
        raise ConfigError(f"{PROFILE}: очакват се адреси за среща само като tcp://hub.example.com:11020.")
    notices = profile.get("notices", [])
    if not isinstance(notices, list) or len(notices) > 8 or any(not matches(SOURCE, item) or len(item) > 1024 for item in notices):
        raise ConfigError(f"{PROFILE}: източниците на известия са адреси като https://example.com/notice.json или nostr+wss://.")
    if cache and not public_url(cache.get("url")):
        raise ConfigError(f"{PROFILE} е публичен и адресът на кеша не може да съдържа парола, дълъг код в пътя или непознати параметри.")
    if cache and not matches(CACHE_KEY, cache.get("key")):
        raise ConfigError(f"{PROFILE}: ключът на кеша трябва да е публичният, като cache-1:...=")


def check_secret(secret):
    if isinstance(secret, dict) and set(secret) == {"join"}:
        if not matches(JOIN_CODE, secret["join"]):
            raise ConfigError(f"{JOIN} не съдържа код от nixagentctl join-code.")
        return
    # SOPS leaves a nested name_unencrypted readable, so only two plain texts are accepted.
    if not isinstance(secret, dict) or set(secret) - set(SECRET):
        raise ConfigError(f"Непознато поле в {SECRETS}.")
    if not matches(SECRET["invite"], secret.get("invite")):
        raise ConfigError(f"{SECRETS} не съдържа покана за nixagent.")
    if "network-secret" in secret and not matches(SECRET["network-secret"], secret["network-secret"]):
        raise ConfigError(f"Неочаквана тайна на мрежата в {SECRETS}.")


def check_encrypted(text, deployment, run):
    """Refuse a readable secret before the disk, Git or the Nix store sees it."""
    bad = ConfigError(f"{ENCRYPTED} не е изцяло шифрован със SOPS. Изтрий го и импортирай отново.")
    if not SOPS_FILE.fullmatch(text):
        raise bad
    keys = [deployment / "keys" / f"{name}.age" for name in ("host", "operator")]
    if not sops_file(text, [run("age-keygen", "-y", str(key)).stdout.strip() for key in keys]):
        raise bad
    secret = {}
    # Only decryption proves that nothing was added inside an encrypted value. Each key checks its own block.
    for key in keys:
        env = {name: value for name, value in os.environ.items() if not name.startswith("SOPS_")}
        plain = run("sops", "--decrypt", "--input-type", "yaml", "--output-type", "json", "/dev/stdin", input=text,
                    env=env | {"SOPS_AGE_KEY_FILE": str(key)}).stdout
        try:
            secret = json.loads(plain)
            check_secret(secret)
        except ValueError:
            raise bad from None
    return secret


def check_saved(deployment, run):
    secret = check_encrypted((deployment / ENCRYPTED).read_text(encoding="utf-8"), deployment, run)
    try:
        profile = read_json(deployment / PROFILE)
        check_profile(profile)
    except ValueError as error:
        raise error if isinstance(error, ConfigError) else ConfigError(f"{PROFILE} е повреден.") from None
    check_pair(profile, secret)


def join_network(code):
    """The service network inside a join code, or None. Errors never repeat the code."""
    try:
        text = code.partition(".")[2]
        network = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))).get("network")
        return None if network is None else network["name"]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ConfigError(f"Кодът в {JOIN} е непълен или повреден.") from None


def check_pair(profile, secret):
    if joins(profile) != ("join" in secret):
        raise ConfigError("Публичният файл и тайната са от различни команди на nixagentctl.")
    if "join" in secret:
        if join_network(secret["join"]) != profile.get("network", {}).get("name"):
            raise ConfigError("Публичният файл и кодът са за различни служебни мрежи.")
        return
    if ("network" in profile) != ("network-secret" in secret):
        raise ConfigError("Публичният файл и тайната са от различни изпълнения на nixagentctl pack.")


def load_pack(directory):
    """Read the directory made by nixagentctl join-code or pack. Errors never repeat its content."""
    directory = Path(directory).expanduser()
    try:
        profile = read_json(directory / PROFILE)
        if isinstance(profile, dict) and joins(profile):
            secret = {"join": (directory / JOIN).read_text(encoding="ascii").strip()}
        else:
            secret = read_json(directory / SECRETS)
    except (OSError, ValueError):
        raise ConfigError(f"Нужна е директория с {PROFILE} и {JOIN} от nixagentctl join-code "
                          f"или с {PROFILE} и {SECRETS} от nixagentctl pack.") from None
    check_profile(profile)
    check_secret(secret)
    check_pair(profile, secret)
    # machine.toml decides what is allowed, so there is only one place to change it.
    profile.pop("mode", None)
    return profile, {key: secret[key] for key in ("join", *SECRET) if key in secret}


def pack_check(value):
    try:
        load_pack(value)
    except ConfigError as error:
        return str(error)
    return True
