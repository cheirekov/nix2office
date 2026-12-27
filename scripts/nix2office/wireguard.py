"""Split a wg-quick .conf into public machine.toml settings and SOPS secrets.

Error messages never repeat a value from the file.
"""
import base64
import hashlib
import ipaddress
import json
from pathlib import Path
import re

from .config import ConfigError, validate_wireguard

INTERFACE_KEYS = {"privatekey": "PrivateKey", "address": "Address", "dns": "DNS", "mtu": "MTU"}
PEER_KEYS = {"publickey": "PublicKey", "presharedkey": "PresharedKey", "allowedips": "AllowedIPs",
             "endpoint": "Endpoint", "persistentkeepalive": "PersistentKeepalive"}
LISTS = {"address", "dns", "allowedips"}
EMPTY = {"wireguard_addresses": [], "wireguard_dns": [], "wireguard_mtu": 0, "wireguard_public_key": "",
         "wireguard_endpoint": "", "wireguard_allowed_ips": [], "wireguard_keepalive": 0,
         "wireguard_autoconnect": False, "wireguard_preshared_key": False}
# Secrets of the profiles imported in this run, by their public settings.
_imported = {}


def _fingerprint(vpn):
    return json.dumps({key: vpn[key] for key in EMPTY if key != "wireguard_autoconnect"}, sort_keys=True)


def _sections(text):
    sections = {"interface": [], "peer": []}
    current = None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            name = line.strip("[]").strip().lower()
            if not line.endswith("]") or name not in sections:
                raise ConfigError(f"WireGuard, ред {number}: непозната секция.")
            current = {}
            sections[name].append(current)
            continue
        key, separator, value = (part.strip() for part in line.partition("="))
        if current is None or not separator or not re.fullmatch(r"[A-Za-z]{1,24}", key):
            raise ConfigError(f"WireGuard, ред {number}: неразпознат ред.")
        known = INTERFACE_KEYS if current in sections["interface"] else PEER_KEYS
        if key.lower() not in known:
            raise ConfigError(f"WireGuard: настройката {key} не се поддържа.")
        key = key.lower()
        if key in LISTS:
            current.setdefault(key, []).extend(item.strip() for item in value.split(",") if item.strip())
        elif key in current:
            raise ConfigError(f"WireGuard: {known[key]} е зададен повече от веднъж.")
        else:
            current[key] = value
    if len(sections["interface"]) != 1 or len(sections["peer"]) != 1:
        raise ConfigError("WireGuard: поддържа се един профил с една [Interface] и точно един [Peer].")
    return sections["interface"][0], sections["peer"][0]


def _key(value, name):
    try:
        if len(base64.b64decode(value, validate=True)) != 32:
            raise ValueError
    except ValueError:
        raise ConfigError(f"WireGuard: {name} липсва или не е валиден ключ.") from None
    return value


def parse_conf(text):
    """Return the public vpn settings and the environment file with the keys."""
    interface, peer = _sections(text)
    env = f'WG_PRIVATE_KEY={_key(interface.get("privatekey", ""), "PrivateKey")}\n'
    preshared = "presharedkey" in peer
    if preshared:
        env += f'WG_PRESHARED_KEY={_key(peer["presharedkey"], "PresharedKey")}\n'
    numbers = {}
    for name, value in (("MTU", interface.get("mtu", "0")),
                        ("PersistentKeepalive", peer.get("persistentkeepalive", "0"))):
        if value.lower() == "off":
            value = "0"
        if not re.fullmatch(r"[0-9]{1,5}", value):
            raise ConfigError(f"WireGuard: {name} трябва да е число.")
        numbers[name] = int(value)
    try:
        addresses = [ipaddress.ip_interface(item).with_prefixlen for item in interface.get("address", [])]
    except ValueError:
        raise ConfigError("WireGuard: невалиден Address.") from None
    try:
        allowed = [ipaddress.ip_network(item, strict=False).with_prefixlen for item in peer.get("allowedips", [])]
    except ValueError:
        raise ConfigError("WireGuard: невалиден AllowedIPs.") from None
    public = {**EMPTY,
              "wireguard_addresses": addresses,
              "wireguard_dns": interface.get("dns", []),
              "wireguard_mtu": numbers["MTU"],
              "wireguard_public_key": peer.get("publickey", ""),
              "wireguard_endpoint": peer.get("endpoint", ""),
              "wireguard_allowed_ips": allowed,
              "wireguard_keepalive": numbers["PersistentKeepalive"],
              "wireguard_preshared_key": preshared}
    _key(public["wireguard_public_key"], "PublicKey")
    # A secret pasted as the peer key would end up in machine.toml and the Nix store.
    secrets = {base64.b64decode(line.split("=", 1)[1]) for line in env.splitlines()}
    if base64.b64decode(public["wireguard_public_key"]) in secrets:
        raise ConfigError("WireGuard: PublicKey на [Peer] съвпада със секретен ключ от файла.")
    validate_wireguard({"wireguard": True, **public})
    return public, env


def read_conf(path):
    try:
        text = Path(path.strip()).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError):
        raise ConfigError("WireGuard: файлът не може да се прочете.") from None
    return parse_conf(text)


def profile_digest(vpn):
    """Tie a secret file to the profile its keys were imported with."""
    return hashlib.sha256(_fingerprint(vpn).encode()).hexdigest()


def secret_matches(vpn, path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return f"profile_unencrypted: {profile_digest(vpn)}" in text.splitlines()


def pending_imports():
    return dict(_imported)


def restore_imports(saved):
    """Forget the keys of an edit which was discarded."""
    _imported.clear()
    _imported.update(saved)


def import_profile(vpn, path):
    """Put the profile from the .conf into vpn and keep its keys for the secret file."""
    public, env = read_conf(path)
    public["wireguard_autoconnect"] = vpn["wireguard_autoconnect"]
    vpn.update(public)
    vpn["wireguard"] = True
    _imported[_fingerprint(vpn)] = env


def imported_env(vpn):
    return _imported.get(_fingerprint(vpn))


def matching_env(vpn, path):
    """Read the keys for an already recorded profile; refuse another profile's file."""
    public, env = read_conf(path)
    if _fingerprint(public) != _fingerprint(vpn):
        raise ConfigError("WireGuard: файлът не съответства на записания профил. Импортирайте го от менюто VPN.")
    return env


def remove_profile(vpn):
    vpn.update({key: list(value) if isinstance(value, list) else value for key, value in EMPTY.items()})


def conf_check(value):
    try:
        read_conf(value)
    except ConfigError as error:
        return str(error)
    return True
