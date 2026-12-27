"""Discover pinned Linux artifacts for the selected upstream applications."""
import base64
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import re
from urllib.request import urlopen

from .config import ConfigError, RELEASE_VERSION, UPSTREAM_PACKAGES
from .software import nix_json


def selected_packages(machine):
    apps, thin = machine["apps"], machine["role"] == "thin"

    def selected(name, group):
        if group == "vpn":
            return machine["vpn"][name.replace("-", "_")] and not (thin and name == "easytier-gui")
        if thin:
            return False
        return name in apps["extra"] if group == "extra" else apps[group]

    return [name for name, package in UPSTREAM_PACKAGES.items() if selected(name, package["group"])]


def required_upstream(machine):
    """Packages which the built revision must know: saved pins and enabled VPN packages."""
    pins = machine["apps"]["upstream_pins"]
    return [*pins, *(name for name in selected_packages(machine)
                     if UPSTREAM_PACKAGES[name]["group"] == "vpn" and name not in pins)]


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
        raise ConfigError("Избери съвместима ревизия на Nix2office за EasyTier и записаните версии извън nixpkgs.")


def version_key(version):
    return tuple(map(int, version.split(".")))


class ReleasePage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.date = ""
        self.assets = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "relative-time" and "no-wrap" in attrs.get("class", "").split():
            self.date = self.date or attrs.get("datetime", "")[:10]
        if tag == "clipboard-copy":
            asset = re.fullmatch(r"Copy to clipboard digest for (.+)", attrs.get("aria-label", ""))
            digest = re.fullmatch(r"clipboard-button-(sha256:[0-9a-f]{64})", attrs.get("id", ""))
            if asset and digest:
                self.assets.append({"name": asset[1], "digest": digest[1]})


def _latest_release(repository):
    base = f"https://github.com/{repository}/releases"
    page = ReleasePage()
    with urlopen(f"{base}/latest", timeout=6) as response:
        match = re.fullmatch(re.escape(base) + r"/tag/(v" + RELEASE_VERSION + ")", response.url)
        if not match:
            raise ValueError("Unexpected upstream release URL")
        page.feed(response.read(2**20).decode("utf-8"))
    assets = ReleasePage()
    with urlopen(f"{base}/expanded_assets/{match[1]}", timeout=6) as response:
        assets.feed(response.read(2**20).decode("utf-8"))
    return {"tag_name": match[1], "draft": False, "prerelease": False,
            "published_at": page.date, "assets": assets.assets}


def _check(name, package, current):
    try:
        release = _latest_release(package["repository"])
        tag = release["tag_name"]
        if release["draft"] or release["prerelease"] or not re.fullmatch("v" + RELEASE_VERSION, tag):
            raise ValueError
        version = tag[1:]
        date = release.get("published_at", "")[:10]
        published = f" ({date})" if date else ""
        if version_key(version) <= version_key(current):
            return name, None, f"{name}: {current}{published if version == current else ''} · актуална версия"
        asset_name = package["asset"].replace("{version}", version)
        asset, = [asset for asset in release["assets"] if asset["name"] == asset_name]
        digest = asset.get("digest") or ""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError
        checksum = base64.b64encode(bytes.fromhex(digest[7:])).decode("ascii")
        return name, {"version": version, "hash": f"sha256-{checksum}"}, f"{name}: {current} → {version}{published}"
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
