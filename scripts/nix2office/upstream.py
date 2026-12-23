"""Discover pinned Linux artifacts for the selected upstream applications."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import re
from urllib.request import Request, urlopen

from .config import ConfigError, RELEASE_VERSION, UPSTREAM_PACKAGES
from .software import nix_json


def selected_packages(machine):
    if machine["role"] == "thin":
        return []
    apps = machine["apps"]
    return [name for name, package in UPSTREAM_PACKAGES.items()
            if (name in apps["extra"] if package["group"] == "extra" else apps[package["group"]])]


def upstream_packages(source):
    # Older machine modules reject the new TOML field. A failed evaluation
    # must also prevent saving pins against an unverified source.
    packages = nix_json(["eval", "--json", f"{source}#lib.upstreamPackages"])
    if not isinstance(packages, dict):
        raise ConfigError("Ревизията не предоставя списък с пакети извън nixpkgs.")
    return packages


def require_upstream_pins(source, pins, *, packages=None):
    if not pins:
        return
    try:
        packages = upstream_packages(source) if packages is None else packages
        compatible = all(
            name in packages
            and all(packages[name].get(field) == UPSTREAM_PACKAGES[name][field]
                    for field in ("repository", "asset", "group"))
            for name in pins
        )
    except (ConfigError, AttributeError):
        compatible = False
    if not compatible:
        raise ConfigError("Избери съвместима ревизия на Nix2office за записаните версии извън nixpkgs.")


def version_key(version):
    return tuple(map(int, version.split(".")))


def _latest_release(repository):
    request = Request(f"https://api.github.com/repos/{repository}/releases/latest",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "nix2office-maintain"})
    with urlopen(request, timeout=4) as response:
        return json.load(response)


def _check(name, package, current):
    try:
        release = _latest_release(package["repository"])
        tag = release["tag_name"]
        if release["draft"] or release["prerelease"] or not re.fullmatch("v" + RELEASE_VERSION, tag):
            raise ValueError
        version = tag[1:]
        if version_key(version) <= version_key(current):
            return name, None, f"{name}: {current} · актуална версия"
        asset_name = package["asset"].replace("{version}", version)
        asset, = [asset for asset in release["assets"] if asset["name"] == asset_name]
        digest = asset.get("digest") or ""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError
        checksum = base64.b64encode(bytes.fromhex(digest[7:])).decode("ascii")
        return name, {"version": version, "hash": f"sha256-{checksum}"}, f"{name}: {current} → {version}"
    except (OSError, KeyError, TypeError, ValueError):
        return name, None, f"{name}: {current} · проверката за съвместимо издание е недостъпна"


def check_updates(source, machine, names):
    packages = upstream_packages(source)
    require_upstream_pins(source, names, packages=packages)
    jobs = []
    for name in names:
        package = packages[name]
        pinned = machine["apps"]["upstream_pins"].get(name, package)
        current = max(pinned["version"], package["version"], key=version_key)
        jobs.append((name, package, current))
    with ThreadPoolExecutor(max_workers=min(5, len(jobs))) as executor:
        results = list(executor.map(lambda job: _check(*job), jobs))
    updates = {name: pin for name, pin, _ in results if pin is not None}
    return updates, [line for _, _, line in results]
