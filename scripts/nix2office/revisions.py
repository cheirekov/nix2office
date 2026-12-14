"""Identify the pinned base and compare selected application versions."""
import json
import re
from functools import cached_property

from .config import ConfigError
from .software import locked_nixpkgs, nix_json


def public_revision(value):
    rev = value.strip()
    if not re.fullmatch(r"[a-f0-9]{40}", rev):
        raise ConfigError("Въведи целия Git идентификатор от 40 малки шестнадесетични знака.")
    return f"github:cheirekov/nix2office/{rev}"


def pick_explicit_revision(q):
    def valid(value):
        try:
            public_revision(value)
        except ConfigError as error:
            return str(error)
        return True

    answer = q.text("Ревизия на Nix2office · 40 знака", validate=valid).ask()
    return public_revision(answer) if answer is not None else None


class Revision:
    def __init__(self, source):
        self.source = source

    @cached_property
    def lock(self):
        return nix_json(["flake", "metadata", "--json", self.source])["locks"]

    @cached_property
    def base(self):
        ref = locked_nixpkgs(self.lock)
        node = self.lock["nodes"][self.lock["root"]]["inputs"]["nixpkgs"]
        record = self.lock["nodes"][node]
        branch = record.get("original", {}).get("ref")
        # Tarball sources have no channel ref. The precise URL is still useful.
        return f"{branch} · {ref.rsplit('/', 1)[-1][:12]}" if branch and ref.startswith("github:") else ref

    def versions(self, machine):
        if machine["role"] == "thin":
            return {}
        apps = machine["apps"]
        options = {
            "browser": apps["browser"], "office": apps["office"], "artcraft": apps["artcraft"],
            "pdfEditor": apps["pdf_editor"], "extra": apps["extra"], "packages": [],
        }
        # Use the same package selection as the NixOS module, including the
        # localized LibreOffice wrapper and custom Craft packages.
        return nix_json(["eval", "--impure", "--json", "--expr", f'''
          let
            project = builtins.getFlake {json.dumps(self.source)};
            pkgs = import project.inputs.nixpkgs {{
              system = "x86_64-linux";
              config.allowUnfree = true;
            }};
            apps = builtins.fromJSON {json.dumps(json.dumps(options))};
            selected = import (project.outPath + "/lib/applications.nix") {{ inherit pkgs apps; }};
            packages = selected.officePackages
              ++ selected.artcraftPackages ++ selected.pdfPackages ++ selected.extraPackages
              ++ pkgs.lib.optional {str(apps["nextcloud"]).lower()} pkgs.nextcloud-client;
          in builtins.listToAttrs (map (p: {{
            name = p.pname or (pkgs.lib.getName p);
            value = p.version or (pkgs.lib.getVersion p);
          }}) packages) // {{ ${{apps.browser}} = selected.browser.package.version; }}
        '''])


def revision_report(candidate, machine, *, previous=None, before=None):
    lines = [f"Избрана ревизия на Nix2office: {candidate.source}"]
    try:
        lines.append(f"Системна база: {candidate.base}")
    except (ConfigError, KeyError, TypeError):
        lines.append("Системна база: метаданните са недостъпни.")
    if previous is not None and previous.source != candidate.source:
        try:
            lines.append(f"Предишна системна база: {previous.base}")
        except (ConfigError, KeyError, TypeError):
            lines.append("Предишна системна база: метаданните са недостъпни.")
    try:
        versions = candidate.versions(machine)
    except ConfigError:
        return "\n".join(lines + ["Версиите на приложенията не могат да се прочетат от избраната ревизия."])
    old = None
    if previous is not None:
        try:
            old = previous.versions(before)
        except ConfigError:
            lines.append("Предишните версии са недостъпни. Показвам избраните версии.")
    if versions or old:
        lines.append("Версии на избраните приложения:")
    for package, version in sorted(versions.items()):
        prior = old.get(package) if old is not None else None
        if prior is not None and prior != version:
            lines.append(f"  {package}: {prior} → {version}")
        else:
            prefix = "+ " if old is not None and package not in old else ""
            lines.append(f"  {prefix}{package}: {version}")
    if old is not None:
        lines.extend(f"  − {name}: {old[name]}" for name in sorted(old.keys() - versions.keys()))
    return "\n".join(lines)
