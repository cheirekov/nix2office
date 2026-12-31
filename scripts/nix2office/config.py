"""The versioned, secret-free machine.toml schema."""
import base64
import copy
import ipaddress
import json
import re
import struct
import tomllib
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    pass


CATALOG = json.loads(Path(__file__).with_name("catalog.json").read_text())
MANAGED_APPS = json.loads(Path(__file__).with_name("managed-apps.json").read_text())
UPSTREAM_PACKAGES = json.loads(Path(__file__).with_name("upstream-packages.json").read_text())
RELEASE_VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
PACKAGE_ATTR = r"[A-Za-z0-9_][A-Za-z0-9_+-]*(\.[A-Za-z0-9_][A-Za-z0-9_+-]*)*"
KIOSK_CLIENTS = json.loads(Path(__file__).with_name("kiosk-clients.json").read_text())

# Written to machine.toml only when set; older pinned revisions reject unknown keys.
OPTIONAL_VPN_KEYS = ("tailscale_auth_key", "easytier", "easytier_gui", "easytier_network",
                     "easytier_peers", "easytier_ipv4",
                     "wireguard_addresses", "wireguard_dns", "wireguard_mtu", "wireguard_public_key",
                     "wireguard_endpoint", "wireguard_allowed_ips", "wireguard_keepalive", "wireguard_autoconnect",
                     "wireguard_preshared_key")

DEFAULTS = {
    "version": 1,
    "hostname": "office-pc",
    "disk": "",
    "boot_mode": "bios",
    "profile": "light",
    "role": "office",
    "boot_splash": True,
    "performance": {"cpu_governor": "auto"},
    "remote_support": {"mode": "off", "id_server": "", "relay_server": "", "public_key": "", "ip_whitelist": [], "direct_ip_access": False},
    "thin_client": {"credentials": "interactive", "allow_other_account": False, "allow_personal_connections": False, "redirect": ["smartcard", "clipboard", "audio", "drives", "usb"], "kep_provider": "", "usb_storage": False, "fullscreen": False, "unicode_keyboard": False, "gfx": "auto", "profiles": [], "portals": [], "aws_workspaces": False, "native_clients": [], "startup": "auto", "startup_profile": ""},
    "tools": {"comma": False},
    "fonts": {"microsoft_core": True, "office_fallbacks": True},
    "devices": {"bluetooth": False, "unfree_firmware": True},
    "user": {"name": "office", "full_name": "Офис", "email": ""},
    "apps": {"browser": "firefox-esr", "office": "libreoffice", "pdf_editor": "pdfarranger", "nextcloud": True, "artcraft": False, "extra": [], "packages": [], "upstream_pins": {}},
    "keyboard": {"bulgarian": "phonetic"},
    "sharing": {"mode": "client", "workgroup": "WORKGROUP", "folder": "Shared", "network": "0.0.0.0/0", "read_only": False},
    "vpn": {"wireguard": True, "tailscale": False, "tailscale_auth_key": False, "zerotier": False, "zerotier_networks": [],
            "easytier": False, "easytier_gui": False, "easytier_network": "", "easytier_peers": [], "easytier_ipv4": "",
            "wireguard_addresses": [], "wireguard_dns": [], "wireguard_mtu": 0, "wireguard_public_key": "",
            "wireguard_endpoint": "", "wireguard_allowed_ips": [], "wireguard_keepalive": 0,
            "wireguard_autoconnect": False, "wireguard_preshared_key": False},
    "admin": {"network": "0.0.0.0/0", "ssh_public_key": ""},
    "agent": {"mode": "off", "connections": False},
    "hardware": {"cpu": "", "cpu_vendor": "unknown", "cpu_family": 0, "cpu_model": 0, "cpu_max_mhz": 0,
                 "frequency_drivers": [], "frequency_governors": [], "frequency_current_governors": [],
                 "memory_mib": 0, "threads": 0, "boot_mode": "unknown", "initrd_modules": [], "pci_ids": [], "usb_ids": [], "bluetooth_detected": False},
}
AWS_WORKSPACES_PROFILE = "aws-workspaces"
# Enabled without a menu item; machine.toml can still hold them for a plain rebuild.
STANDARD_EXTRAS = (("fonts", "office_fallbacks"), ("fonts", "microsoft_core"), ("devices", "unfree_firmware"))
AGENT_MODES = {
    "off": "Изключен",
    "report": "Само отчет",
    "stage": "Отчет и сваляне",
    "apply": "Отчет, сваляне и прилагане",
}
BROWSERS = ("firefox-esr", "chromium", "brave", "google-chrome")
KEP_PROVIDERS = {
    "unspecified": "Ще избера по-късно",
    "b-trust": "B-Trust (Борика)",
    "infonotary": "InfoNotary",
    "stampit": "StampIT (Информационно обслужване)",
    "evrotrust": "Evrotrust",
    "edocs": "eDocs Bulgaria",
    "other": "Друг доставчик",
}
OFFICES = ("libreoffice", "onlyoffice", "none")
PDF_EDITORS = ("none", "pdfarranger", "xournalpp", "both")
GPU_MODULES = ("i915", "xe", "amdgpu", "radeon", "nouveau")
CPU_GOVERNORS = ("auto", "schedutil", "ondemand", "powersave", "performance")
RESERVED_USERS = {
    "root", "admin", "nixos", "nobody", "lightdm", "daemon", "bin", "sys", "sync",
    "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data", "backup",
    "list", "irc", "gnats", "messagebus", "polkituser", "sshd", "ntp", "chrony",
    "dbus", "avahi", "cups", "rpc",
}


def enable_standard_extras(machine):
    """Switch on the standard extras. Return whether anything was off."""
    changed = False
    for section, key in STANDARD_EXTRAS:
        changed = changed or not machine[section][key]
        machine[section][key] = True
    return changed


def missing_standard_extras(raw):
    """Changes which write every standard extra into a parsed machine.toml."""
    changes = {}
    for section, key in STANDARD_EXTRAS:
        if raw.get(section, {}).get(key) is not True:
            changes.setdefault(section, {})[key] = True
    return changes


def as_recorded(machine, raw):
    """Show an absent key the way an older pinned revision builds it."""
    recorded = {section: dict(value) if isinstance(value, dict) else value for section, value in machine.items()}
    for section, key in STANDARD_EXTRAS:
        if key not in raw.get(section, {}):
            recorded[section][key] = key == "office_fallbacks"
    return recorded


def text(value, field, limit=512):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ConfigError(f"{field}: expected text without control characters (up to {limit} characters).")
    return value


def pattern(value, field, regex):
    text(value, field)
    if not re.fullmatch(regex, value):
        raise ConfigError(f"{field}: invalid format.")


def managed_app_route(attr, name=""):
    return next(
        (route for regex, route in MANAGED_APPS.items()
         if re.fullmatch(regex, attr.rsplit(".", 1)[-1]) or re.fullmatch(regex, name)),
        None,
    )


def kiosk_client_names(thin):
    return ([AWS_WORKSPACES_PROFILE] if thin["aws_workspaces"] else []) + thin["native_clients"]


def validate_connection_name(value, used):
    pattern(value, "Име на връзката", r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
    if value in used:
        raise ConfigError("Името вече се използва. Избери друго име на връзката.")


def validate_portal_url(value):
    pattern(value, "HTTPS адрес",
            r"https://([A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?|\[[A-Fa-f0-9:.]+\])(:[0-9]{1,5})?([/?#][^\s\\]*)?")
    try:
        urlsplit(value).port
    except ValueError:
        raise ConfigError("HTTPS адресът съдържа невалиден хост или порт.") from None


def validate_public_key(value):
    text(value, "admin.ssh_public_key", 16384)
    if not value:
        return
    parts = value.split()
    supported = {"ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
                 "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com"}
    try:
        if len(parts) < 2 or parts[0] not in supported:
            raise ValueError
        blob = base64.b64decode(parts[1], validate=True)
        length = struct.unpack(">I", blob[:4])[0]
        if blob[4:4 + length].decode("ascii") != parts[0] or len(blob) <= 4 + length:
            raise ValueError
    except (ValueError, UnicodeError, struct.error):
        raise ConfigError("admin.ssh_public_key: expected one OpenSSH public key, never a private key.") from None


def validate_wireguard(vpn):
    """Check the public part of the single wg-office profile; keys live in SOPS."""
    lists = {name: vpn.get("wireguard_" + name, []) for name in ("addresses", "dns", "allowed_ips")}
    for name, values in lists.items():
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ConfigError(f"vpn.wireguard_{name}: очаква се списък.")
    numbers = {name: vpn.get("wireguard_" + name, 0) for name in ("mtu", "keepalive")}
    flags = [vpn.get("wireguard_" + name, False) for name in ("autoconnect", "preshared_key")]
    public_key = text(vpn.get("wireguard_public_key", ""), "vpn.wireguard_public_key", 44)
    endpoint = text(vpn.get("wireguard_endpoint", ""), "vpn.wireguard_endpoint")
    if any(type(value) is not int for value in numbers.values()) or any(type(flag) is not bool for flag in flags):
        raise ConfigError("vpn.wireguard_*: невалиден тип на MTU, keepalive или отметка.")
    if not public_key:
        if endpoint or any(lists.values()) or any(numbers.values()) or any(flags):
            raise ConfigError("WireGuard профилът изисква vpn.wireguard_public_key.")
        return
    if not vpn.get("wireguard"):
        raise ConfigError("Включи vpn.wireguard, преди да задаваш профил.")
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}=", public_key):
        raise ConfigError("vpn.wireguard_public_key: невалиден публичен ключ.")
    match = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9._-]+):([0-9]{1,5})", endpoint)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise ConfigError("vpn.wireguard_endpoint: очаква се host:port.")
    try:
        if not lists["addresses"] or not lists["allowed_ips"]:
            raise ValueError
        for value in lists["addresses"]:
            ipaddress.ip_interface(value)
        for value in lists["allowed_ips"]:
            ipaddress.ip_network(value)
        if any("/" not in value or "%" in value for value in lists["addresses"] + lists["allowed_ips"]):
            raise ValueError
    except ValueError:
        raise ConfigError("WireGuard: нужни са Address и AllowedIPs като адреси с префикс.") from None
    if any(not re.fullmatch(r"[A-Za-z0-9.:_-]{1,253}", value) for value in lists["dns"]):
        raise ConfigError("vpn.wireguard_dns: очакват се IP адреси или домейни.")
    families = {ipaddress.ip_interface(value).version for value in lists["addresses"]}
    for value in lists["dns"]:
        try:
            version = ipaddress.ip_address(value).version
        except ValueError:
            continue
        if version not in families:
            raise ConfigError(f"WireGuard: DNS сървър по IPv{version} изисква и IPv{version} Address.")
    if numbers["mtu"] and not 576 <= numbers["mtu"] <= 9200:
        raise ConfigError("vpn.wireguard_mtu: извън допустимия диапазон.")
    if not 0 <= numbers["keepalive"] <= 65535:
        raise ConfigError("vpn.wireguard_keepalive: извън допустимия диапазон.")


def validate_easytier(vpn):
    name = text(vpn["easytier_network"], "vpn.easytier_network", 64)
    peers = vpn["easytier_peers"]
    if not isinstance(peers, list) or any(
            not isinstance(peer, str) or len(peer) > 255
            or not re.fullmatch(r"(tcp|udp|ws|wss|wg|quic|txt|srv|http|https)://[A-Za-z0-9._~:/?#\[\]@%=&+-]+", peer)
            for peer in peers):
        raise ConfigError("vpn.easytier_peers: очакват се адреси като tcp://vpn.example.com:11010.")
    address = text(vpn["easytier_ipv4"], "vpn.easytier_ipv4")
    if address:
        try:
            if not re.fullmatch(r"[0-9.]+(/([1-9]|[12][0-9]|30))?", address):
                raise ValueError
            ipaddress.IPv4Interface(address)
        except ValueError:
            raise ConfigError("vpn.easytier_ipv4: очаква се IPv4 адрес, напр. 10.144.144.2/24.") from None
    if vpn["easytier"] and not name.strip():
        raise ConfigError("vpn.easytier_network: въведи име на EasyTier мрежата.")
    if not vpn["easytier"] and (name or peers or address):
        raise ConfigError("Включи vpn.easytier, преди да задаваш мрежа, peers или IPv4.")


def validate_machine(raw):
    """Validate before any key generation, file creation or Nix evaluation."""
    if not isinstance(raw, dict):
        raise ConfigError("Expected a TOML document.")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ConfigError("Unknown top-level field(s): " + ", ".join(sorted(unknown)) + ". Secrets do not belong in machine.toml.")
    m = copy.deepcopy(DEFAULTS)
    if raw.get("profile") == "standard":
        m["apps"]["pdf_editor"] = "both"
    for key, value in raw.items():
        if isinstance(DEFAULTS[key], dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{key}: expected a table.")
            unknown = set(value) - set(DEFAULTS[key])
            if unknown:
                raise ConfigError(f"Unknown {key} field(s): " + ", ".join(sorted(unknown)) + ". No passwords or private keys are accepted.")
            m[key].update(value)
        else:
            m[key] = value
    for key in ("hostname", "disk", "boot_mode", "profile"):
        text(m[key], key)
    if type(m["version"]) is not int or m["version"] != 1:
        raise ConfigError("Only machine.toml version = 1 is supported.")
    pattern(m["hostname"], "hostname", r"[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]")
    pattern(m["disk"], "disk", r"/dev/disk/by-id/[A-Za-z0-9_.:+-]+")
    if Path(m["disk"]).name in {".", ".."} or re.search(r"-part[0-9]+$", m["disk"]):
        raise ConfigError("disk: select a whole disk by-id, not a partition.")
    for field, choices in (("boot_mode", ("bios", "uefi")), ("profile", ("light", "standard"))):
        if m[field] not in choices:
            raise ConfigError(f"{field}: choose from {', '.join(choices)}.")
    user = m["user"]
    pattern(user["name"], "user.name", r"[a-z_][a-z0-9_.-]{0,30}")
    if user["name"] in RESERVED_USERS or user["name"].startswith(("nixbld", "systemd-")):
        raise ConfigError("user.name: choose a separate desktop account, not a reserved system/admin name.")
    text(user["full_name"], "user.full_name", 128)
    if not user["full_name"].strip() or any(c in user["full_name"] for c in ":,"):
        raise ConfigError("user.full_name: enter a displayed name without GECOS separators (: or comma).")
    text(user["email"], "user.email", 254)
    if user["email"] and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", user["email"]):
        raise ConfigError("user.email: enter an e-mail address, or leave it empty.")
    for key, choices in (("browser", BROWSERS), ("office", OFFICES), ("pdf_editor", PDF_EDITORS)):
        if m["apps"][key] not in choices:
            raise ConfigError(f"apps.{key}: choose from {', '.join(choices)}.")
    if m["keyboard"]["bulgarian"] not in ("phonetic", "bds"):
        raise ConfigError("keyboard.bulgarian: choose phonetic or bds.")
    r = m["remote_support"]
    if r["mode"] not in ("off", "consent", "unattended"):
        raise ConfigError("remote_support.mode: choose off, consent or unattended.")
    if type(r["direct_ip_access"]) is not bool:
        raise ConfigError("remote_support.direct_ip_access: expected true or false.")
    for key in ("id_server", "relay_server"):
        text(r[key], "remote_support." + key)
        if r[key] and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?", r[key]):
            raise ConfigError("remote_support: use a hostname/IPv4 with optional port.")
        if ":" in r[key] and not 1 <= int(r[key].rsplit(":", 1)[1]) <= 65535:
            raise ConfigError("remote_support: invalid port.")
    text(r["public_key"], "remote_support.public_key")
    if r["public_key"]:
        try:
            if len(base64.b64decode(r["public_key"], validate=True)) != 32:
                raise ValueError
        except (ValueError, base64.binascii.Error):
            raise ConfigError("remote_support.public_key: expected a base64 32-byte public key.") from None
    if r["mode"] != "off" and not all(r[k] for k in ("id_server", "relay_server", "public_key")):
        raise ConfigError("remote_support: provide both servers and the public key.")
    whitelist = r["ip_whitelist"]
    if not isinstance(whitelist, list) or len(whitelist) != len(set(whitelist)):
        raise ConfigError("remote_support.ip_whitelist: expected a list of unique IPv4 CIDRs.")
    for entry in whitelist:
        text(entry, "remote_support.ip_whitelist")
        try:
            if not re.fullmatch(r"[0-9.]+/(0|[1-9][0-9]?)", entry):
                raise ValueError
            ipaddress.IPv4Network(entry)
        except ValueError:
            raise ConfigError(
                "remote_support.ip_whitelist: expected an IPv4 CIDR /0 through /32, "
                "e.g. 192.168.1.0/24 or 203.0.113.10/32; 0.0.0.0/0 or an empty list allows access from anywhere."
            ) from None
    extra = m["apps"]["extra"]
    if not isinstance(extra, list) or any(not isinstance(x, str) or x not in CATALOG for x in extra) or len(set(extra)) != len(extra):
        raise ConfigError("apps.extra: choose unique application IDs from the supported catalog.")
    packages = m["apps"]["packages"]
    if not isinstance(packages, list):
        raise ConfigError("apps.packages: expected a list of nixpkgs attribute paths.")
    for attr in packages:
        pattern(attr, "apps.packages", PACKAGE_ATTR)
        if route := managed_app_route(attr):
            raise ConfigError(f"apps.packages: {attr}: използвай «{route}».")
    if len(set(packages)) != len(packages):
        raise ConfigError("apps.packages: expected unique nixpkgs attribute paths.")
    pins = m["apps"]["upstream_pins"]
    if not isinstance(pins, dict) or set(pins) - UPSTREAM_PACKAGES.keys():
        raise ConfigError("apps.upstream_pins: очакват се познати пакети извън nixpkgs.")
    for name, pin in pins.items():
        field = f"apps.upstream_pins.{name}"
        if not isinstance(pin, dict) or set(pin) != {"version", "hash"}:
            raise ConfigError(f"{field} изисква версия и SHA-256.")
        pattern(pin["version"], field + ".version", RELEASE_VERSION)
        pattern(pin["hash"], field + ".hash", r"sha256-[A-Za-z0-9+/]{43}=")
    if type(m["tools"]["comma"]) is not bool:
        raise ConfigError("tools.comma: expected true or false.")
    for key, value in m["fonts"].items():
        if type(value) is not bool:
            raise ConfigError(f"fonts.{key}: expected true or false.")
    sharing = m["sharing"]
    if sharing["mode"] not in ("client", "both"):
        raise ConfigError("sharing.mode: choose client or both.")
    pattern(sharing["workgroup"], "sharing.workgroup", r"[A-Za-z0-9][A-Za-z0-9_-]{0,14}")
    pattern(sharing["folder"], "sharing.folder", r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
    if sharing["folder"].lower() in {"global", "homes", "printers"}:
        raise ConfigError("sharing.folder: choose a folder name other than a reserved Samba section.")
    for field, value in (("sharing.network", sharing["network"]), ("admin.network", m["admin"]["network"])):
        text(value, field)
        try:
            if not re.fullmatch(r"[0-9.]+/(0|[1-9][0-9]?)", value):
                raise ValueError
            ipaddress.IPv4Network(value)
        except ValueError:
            hint = "192.168.1.0/24 or one IP /32; 0.0.0.0/0 allows every IPv4 source"
            raise ConfigError(f"{field}: expected an explicit IPv4 CIDR, e.g. {hint}.") from None
    validate_public_key(m["admin"]["ssh_public_key"])
    if m["agent"]["mode"] not in AGENT_MODES:
        raise ConfigError("agent.mode: избери off, report, stage или apply.")
    if not isinstance(m["agent"]["connections"], bool):
        raise ConfigError("agent.connections трябва да е true или false.")
    for field, value in (("boot_splash", m["boot_splash"]), ("apps.nextcloud", m["apps"]["nextcloud"]), ("apps.artcraft", m["apps"]["artcraft"]),
                         ("sharing.read_only", sharing["read_only"]),
                         *(("vpn." + k, m["vpn"][k]) for k in ("wireguard", "tailscale", "tailscale_auth_key", "zerotier", "easytier", "easytier_gui"))):
        if type(value) is not bool:
            raise ConfigError(f"{field}: expected true or false.")
    networks = m["vpn"]["zerotier_networks"]
    if not isinstance(networks, list) or any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-fA-F]{16}", v) for v in networks):
        raise ConfigError("vpn.zerotier_networks: expected a list of 16-digit hexadecimal network IDs.")
    if networks and not m["vpn"]["zerotier"]:
        raise ConfigError("Enable vpn.zerotier before supplying its network IDs.")
    validate_easytier(m["vpn"])
    validate_wireguard(m["vpn"])
    if m["vpn"]["tailscale_auth_key"] and not m["vpn"]["tailscale"]:
        raise ConfigError("Включи vpn.tailscale, преди да задаваш vpn.tailscale_auth_key.")
    for key, value in m["devices"].items():
        if type(value) is not bool:
            raise ConfigError(f"devices.{key}: expected true or false.")
    h = m["hardware"]
    if type(h["bluetooth_detected"]) is not bool:
        raise ConfigError("hardware.bluetooth_detected: expected true or false.")
    for key, regex in (("pci_ids", r"[0-9a-f]{6}:[0-9a-f]{4}:[0-9a-f]{4}:[A-Za-z0-9_-]+"), ("usb_ids", r"[0-9a-f]{4}:[0-9a-f]{4}")):
        if not isinstance(h[key], list) or any(not isinstance(v, str) or not re.fullmatch(regex, v) for v in h[key]):
            raise ConfigError(f"hardware.{key}: invalid device inventory.")
    text(h["cpu"], "hardware.cpu")
    if h["cpu_vendor"] not in ("intel", "amd", "unknown") or h["boot_mode"] not in ("bios", "uefi", "unknown"):
        raise ConfigError("hardware: invalid CPU vendor or detected boot mode.")
    for key in ("memory_mib", "threads", "cpu_family", "cpu_model", "cpu_max_mhz"):
        if type(h[key]) is not int or h[key] < 0:
            raise ConfigError(f"hardware.{key}: expected a non-negative integer.")
    if not isinstance(h["initrd_modules"], list) or any(v not in GPU_MODULES for v in h["initrd_modules"]):
        raise ConfigError("hardware.initrd_modules: unsupported early graphics driver.")
    for key in ("frequency_drivers", "frequency_governors", "frequency_current_governors"):
        if not isinstance(h[key], list) or any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", v) for v in h[key]):
            raise ConfigError(f"hardware.{key}: expected a list of driver/governor names.")
    governor = m["performance"]["cpu_governor"]
    if governor not in CPU_GOVERNORS:
        raise ConfigError("performance.cpu_governor: choose auto, schedutil, ondemand, powersave or performance.")
    if governor != "auto" and h["frequency_governors"] and governor not in h["frequency_governors"]:
        raise ConfigError("performance.cpu_governor: not available in this target's hardware snapshot; re-probe before selecting another governor.")
    if m["role"] not in ("office", "hybrid", "thin"):
        raise ConfigError("role: choose office, hybrid or thin.")
    tc = m["thin_client"]
    if type(tc["allow_other_account"]) is not bool:
        raise ConfigError("thin_client.allow_other_account: expected true or false.")
    if type(tc["allow_personal_connections"]) is not bool:
        raise ConfigError("thin_client.allow_personal_connections: expected true or false.")
    if type(tc["usb_storage"]) is not bool:
        raise ConfigError("thin_client.usb_storage: expected true or false.")
    if tc["usb_storage"] and m["role"] != "thin":
        raise ConfigError("thin_client.usb_storage: available for the thin kiosk role.")
    if tc["credentials"] not in ("interactive", "sops"):
        raise ConfigError("thin_client.credentials: choose interactive or sops.")
    if type(tc["fullscreen"]) is not bool:
        raise ConfigError("thin_client.fullscreen: expected true or false.")
    if type(tc["unicode_keyboard"]) is not bool:
        raise ConfigError("thin_client.unicode_keyboard: expected true or false.")
    if tc["gfx"] not in ("auto", "rfx", "software"):
        raise ConfigError("thin_client.gfx: choose auto, rfx or software.")
    redirect_choices = {"smartcard", "clipboard", "audio", "drives", "usb"}
    if not isinstance(tc["redirect"], list) or len(tc["redirect"]) != len(set(tc["redirect"])) or any(v not in redirect_choices for v in tc["redirect"]):
        raise ConfigError("thin_client.redirect: unique names from smartcard, clipboard, audio, drives, usb.")
    provider = text(tc["kep_provider"], "thin_client.kep_provider")
    if provider and provider not in KEP_PROVIDERS:
        raise ConfigError("thin_client.kep_provider: unknown provider.")
    if m["role"] == "thin" and provider and "smartcard" not in tc["redirect"]:
        raise ConfigError("thin_client.kep_provider: add smartcard to thin_client.redirect.")
    profiles = tc["profiles"]
    if not isinstance(profiles, list):
        raise ConfigError("thin_client.profiles: expected a list of profiles.")
    seen = set()
    for prof in profiles:
        if not isinstance(prof, dict):
            raise ConfigError("thin_client.profiles: each profile must be a table.")
        unknown = set(prof) - {"name", "host", "user", "port", "remote_apps"}
        if unknown:
            raise ConfigError("thin_client.profiles: unknown field(s) " + ", ".join(sorted(unknown)) + ".")
        name = prof.get("name", "")
        validate_connection_name(name, seen)
        seen.add(name)
        host = prof.get("host", "")
        text(host, "thin_client.profiles[].host")
        if not host:
            raise ConfigError("thin_client.profiles[].host: required.")
        rdp_user = prof.get("user", "")
        text(rdp_user, "thin_client.profiles[].user")
        if not rdp_user:
            raise ConfigError("thin_client.profiles[].user: required.")
        port = prof.get("port", 3389)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ConfigError("thin_client.profiles[].port: expected an integer 1..65535.")
        remote_apps = prof.get("remote_apps", [])
        if not isinstance(remote_apps, list) or any(not isinstance(v, str) or not v.strip() for v in remote_apps):
            raise ConfigError("thin_client.profiles[].remote_apps: expected a list of non-empty names or full paths.")
    portals = tc["portals"]
    if not isinstance(portals, list):
        raise ConfigError("thin_client.portals: expected a list of portals.")
    for portal in portals:
        if not isinstance(portal, dict) or set(portal) != {"name", "url"}:
            raise ConfigError("thin_client.portals: each portal requires name and url.")
        name = portal["name"]
        validate_connection_name(name, seen)
        seen.add(name)
        validate_portal_url(portal["url"])
    if type(tc["aws_workspaces"]) is not bool:
        raise ConfigError("thin_client.aws_workspaces: expected true or false.")
    clients = tc["native_clients"]
    if (
        not isinstance(clients, list)
        or any(not isinstance(name, str) or name not in KIOSK_CLIENTS or name == AWS_WORKSPACES_PROFILE
               for name in clients)
        or len(set(clients)) != len(clients)
    ):
        raise ConfigError("thin_client.native_clients: expected unique native client names from the kiosk catalog.")
    for name in kiosk_client_names(tc):
        validate_connection_name(name, seen)
        seen.add(name)
    if tc["startup"] not in ("auto", "menu"):
        raise ConfigError("thin_client.startup: choose auto or menu.")
    start = text(tc["startup_profile"], "thin_client.startup_profile")
    if start and (tc["startup"] != "auto" or start not in seen):
        raise ConfigError("thin_client.startup_profile: choose an existing profile for automatic startup.")
    if m["role"] != "thin" and (portals or tc["aws_workspaces"] or tc["startup"] != "auto" or start):
        raise ConfigError("thin_client: HTTPS portals, AWS WorkSpaces and startup selection are available in the thin kiosk role.")
    if m["role"] != "thin" and any(
        m["role"] != "hybrid" or not KIOSK_CLIENTS[name].get("hybrid") for name in clients
    ):
        raise ConfigError("thin_client.native_clients: these clients are available only in the thin kiosk role.")
    if m["role"] == "hybrid" and not profiles:
        raise ConfigError("thin_client: at least one RDP profile is required in the hybrid role.")
    if m["role"] == "thin" and not seen:
        raise ConfigError("thin_client: add at least one RDP, HTTPS or native client connection in the thin kiosk role.")
    if m["role"] == "thin" and not profiles and (tc["usb_storage"] or provider
            or tc["credentials"] == "sops" or tc["allow_other_account"] or tc["allow_personal_connections"]):
        raise ConfigError("thin_client: RDP permissions and secrets require an RDP profile.")
    return m


def load_machine(path):
    try:
        return validate_machine(tomllib.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, tomllib.TOMLDecodeError) as e:
        # TOML parser diagnostics can include the offending line, possibly a secret.
        raise ConfigError(f"Cannot read machine.toml ({type(e).__name__}); check its syntax and location.") from None


def toml_value(value):
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key} = {toml_value(item)}" for key, item in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(toml_value, value)) + "]"
    return json.dumps(value, ensure_ascii=False).replace("\x7f", r"\u007f")


def dump_machine(machine):
    m = validate_machine(machine)
    nl = chr(10)
    lines = ["# Nix2office configuration. Never put passwords, tokens or private keys here."]
    for key, value in m.items():
        if not isinstance(value, (dict, list)):
            lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    for section, values in m.items():
        if not isinstance(values, dict):
            continue
        # Older pinned revisions reject an unknown section.
        if section == "agent" and values["mode"] == "off":
            continue
        lines.extend(("", f"[{section}]"))
        arrays_of_tables = {}
        for key, value in values.items():
            if section == "apps" and key in ("packages", "upstream_pins") and not value:
                continue
            # Older pinned revisions reject unknown keys.
            if section == "agent" and key == "connections" and not value:
                continue
            if section == "vpn" and key in OPTIONAL_VPN_KEYS and not value:
                continue
            if section == "thin_client" and key in ("kep_provider", "usb_storage", "allow_other_account", "allow_personal_connections", "aws_workspaces", "native_clients") and not value:
                continue
            if isinstance(value, list) and value and isinstance(value[0], dict):
                arrays_of_tables[key] = value
            else:
                lines.append(f"{key} = {toml_value(value)}")
        for key, items in arrays_of_tables.items():
            for item in items:
                lines.extend(("", f"[[{section}.{key}]]"))
                for k, v in item.items():
                    lines.append(f"{k} = {json.dumps(v, ensure_ascii=False)}")
    return nl.join(lines) + nl
