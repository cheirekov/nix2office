"""Discover and persist a deployment-only pin on the project's stable NixOS channel."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from urllib.request import urlopen

from .config import ConfigError
from .software import nix_json


NIXPKGS_REF = r"github:NixOS/nixpkgs/[0-9a-f]{40}"
NIXPKGS_FOLLOWS = 'inputs.nixpkgs.follows = "nix2office/nixpkgs";'
OVERRIDE_FOLLOWS = 'inputs.nix2office.inputs.nixpkgs.follows = "nixpkgs";'
PIN_LINE = re.compile(r'^([ \t]*inputs\.nixpkgs\.url\s*=\s*)"(' + NIXPKGS_REF + r')"(\s*;)', re.M)


@dataclass(frozen=True)
class SystemPin:
    ref: str
    timestamp: int

    @property
    def label(self):
        date = datetime.fromtimestamp(self.timestamp, timezone.utc).date()
        return f"{date} ({self.ref.rsplit('/', 1)[-1][:12]})"


def system_pin(flake_text):
    match = PIN_LINE.search(flake_text)
    if match and OVERRIDE_FOLLOWS in flake_text:
        return match[2]
    return None


def pin_system(flake_text, ref):
    if not re.fullmatch(NIXPKGS_REF, ref):
        raise ConfigError("Невалидна фиксирана ревизия на nixpkgs.")
    if system_pin(flake_text):
        return PIN_LINE.sub(lambda match: f'{match[1]}"{ref}"{match[3]}', flake_text, count=1)
    if flake_text.count(NIXPKGS_FOLLOWS) != 1 or PIN_LINE.search(flake_text) or OVERRIDE_FOLLOWS in flake_text:
        raise ConfigError("Този deployment има собствена схема за nixpkgs. Провери inputs във flake.nix.")
    return flake_text.replace(NIXPKGS_FOLLOWS,
                              f'inputs.nixpkgs.url = "{ref}";\n  {OVERRIDE_FOLLOWS}', 1)


def check_system_update(revision):
    lock = revision.metadata["locks"]
    record = lock["nodes"][lock["nodes"][lock["root"]]["inputs"]["nixpkgs"]]
    origin = record["original"]
    channel = origin.get("ref", "")
    if (origin.get("owner"), origin.get("repo")) != ("NixOS", "nixpkgs") or not re.fullmatch(r"nixos-\d\d\.\d\d", channel):
        return None, None, "Избраната ревизия няма поддържан официален NixOS stable канал."
    current = SystemPin(revision.nixpkgs, revision.nixpkgs_timestamp)
    with urlopen(f"https://channels.nixos.org/{channel}/git-revision", timeout=6) as response:
        sha = response.read(64).decode("ascii").strip()
    ref = f"github:NixOS/nixpkgs/{sha}"
    if not re.fullmatch(NIXPKGS_REF, ref):
        raise ConfigError("Невалидна ревизия от NixOS канала.")
    if current.ref == ref:
        return current, None, f"{channel} · {current.label} · актуален"
    latest = SystemPin(ref, nix_json(["flake", "metadata", "--json", ref])["lastModified"])
    if latest.timestamp < current.timestamp:
        return current, None, f"{channel} · запазвам {current.label}, каналът предлага по-стара ревизия"
    return current, latest, f"{channel} · {current.label} → {latest.label}"
