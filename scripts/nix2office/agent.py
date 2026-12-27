"""Access files of the nixagent service; the invitation and network secret go to SOPS."""
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from .config import ConfigError


PROFILE = "nixagent.json"
SECRETS = "nixagent-secret.json"
ENCRYPTED = "nixagent.yaml"


def configured(deployment):
    return (deployment / PROFILE).is_file() and (deployment / ENCRYPTED).is_file()


# Every line that SOPS writes after "sops:" for age recipients.
SOPS_METADATA = re.compile(
    r" +(age:|(- )?recipient: age1[a-z0-9]+|(- )?enc: \||-----(BEGIN|END) AGE ENCRYPTED FILE-----|[A-Za-z0-9+/]{1,64}={0,2}"
    r"|lastmodified: \"[0-9TZ:-]+\"|mac: ENC\[AES256_GCM,[^\[\]\s]+\]|unencrypted_suffix: _unencrypted|version: [0-9.]+)")


def public_url(value):
    try:
        url = urlsplit(value)
        query = parse_qsl(url.query, keep_blank_values=True, strict_parsing=bool(url.query))
    except (ValueError, TypeError, AttributeError):
        return False
    names = [name for name, _ in query]
    return (bool(url.scheme and url.netloc) and "@" not in value and not url.fragment
            and len(names) == len(set(names)) and set(names) <= {"region", "endpoint", "scheme", "profile", "priority"}
            and all(re.fullmatch(r"[A-Za-z0-9.:/_-]+", item) for _, item in query))


def check_profile(profile):
    if not isinstance(profile, dict) or profile.get("v") != 1:
        raise ConfigError("Неподдържана версия на файловете от nixagentctl pack.")
    network, cache = profile.get("network", {}), profile.get("cache", {})
    if (set(profile) - {"v", "name", "mode", "network", "cache"} or not isinstance(network, dict)
            or not isinstance(cache, dict) or set(network) - {"name", "address", "hub", "local", "peers"}
            or set(cache) - {"url", "key"}):
        raise ConfigError(f"Непознато поле в {PROFILE}.")
    peers = network.get("peers", [])
    if not isinstance(peers, list) or any(not re.fullmatch(r"[a-z]+://[A-Za-z0-9.:\[\]-]+:[0-9]+", str(peer)) for peer in peers):
        raise ConfigError(f"{PROFILE}: очакват се адреси за среща само като tcp://hub.example.com:11020.")
    if cache and not public_url(cache.get("url")):
        raise ConfigError(f"{PROFILE} е публичен и адресът на кеша не може да съдържа парола или непознати параметри.")


def check_saved(deployment):
    """Refuse a readable secret before Git or the Nix store sees it."""
    found = set()
    for line in (deployment / ENCRYPTED).read_text(encoding="utf-8").splitlines():
        # SOPS writes one line for each value and then its own indented metadata.
        value = re.fullmatch(r"(invite|network-secret): ENC\[AES256_GCM,[^\[\]\s]+\]", line)
        if value and "sops" not in found and value[1] not in found:
            found.add(value[1])
        elif line == "sops:" and "sops" not in found:
            found.add("sops")
        elif not ("sops" in found and SOPS_METADATA.fullmatch(line)):
            raise ConfigError(f"{ENCRYPTED} не е изцяло шифрован със SOPS. Изтрий го и импортирай отново.")
    if not {"invite", "sops"} <= found:
        raise ConfigError(f"{ENCRYPTED} не е изцяло шифрован със SOPS. Изтрий го и импортирай отново.")
    try:
        check_profile(json.loads((deployment / PROFILE).read_text(encoding="utf-8")))
    except ValueError as error:
        raise error if isinstance(error, ConfigError) else ConfigError(f"{PROFILE} е повреден.") from None


def load_pack(directory):
    """Read the directory made by nixagentctl pack. Errors never repeat its content."""
    directory = Path(directory).expanduser()
    try:
        profile = json.loads((directory / PROFILE).read_text(encoding="utf-8"))
        secret = json.loads((directory / SECRETS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError(f"Нужна е директория от nixagentctl pack с {PROFILE} и {SECRETS}.") from None
    check_profile(profile)
    if not isinstance(secret, dict) or set(secret) - {"invite", "network-secret"}:
        raise ConfigError(f"Непознато поле в {SECRETS}.")
    if not re.fullmatch(r"nixagent1\.[A-Za-z0-9_-]+", str(secret.get("invite", ""))):
        raise ConfigError(f"{SECRETS} не съдържа покана за nixagent.")
    if ("network" in profile) != bool(secret.get("network-secret")):
        raise ConfigError("Публичният файл и тайната са от различни изпълнения на nixagentctl pack.")
    # machine.toml decides what is allowed, so there is only one place to change it.
    profile.pop("mode", None)
    return profile, secret


def pack_check(value):
    try:
        load_pack(value)
    except ConfigError as error:
        return str(error)
    return True
