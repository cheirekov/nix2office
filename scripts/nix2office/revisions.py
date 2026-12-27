"""Identify the pinned base and compare selected application versions."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from .config import ConfigError
from .software import locked_nixpkgs, nix_json


PROJECT_REPOSITORY = "cheirekov/nix2office"
GITHUB_TOKEN = os.environ.pop("NIX2OFFICE_GITHUB_TOKEN", "").strip()
SHA = re.compile(r"[a-f0-9]{40}")


@dataclass(frozen=True)
class RevisionOption:
    source: str
    label: str


@dataclass(frozen=True)
class UpdateCheck:
    message: str
    source: str | None = None
    newer: tuple[RevisionOption, ...] = ()
    previous: tuple[RevisionOption, ...] = ()
    current: RevisionOption | None = None

    def label(self, source):
        for option in (self.current, *self.newer, *self.previous):
            if option and option.source == source:
                return option.label
        sha = source_sha(source)
        return sha[:12] if sha else source


def github_json(repository, path):
    request = Request(f"https://api.github.com/repos/{repository}{path}",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "nix2office"})
    if GITHUB_TOKEN:
        # Keep the optional credential on the original HTTPS API request.
        request.add_unredirected_header("Authorization", f"Bearer {GITHUB_TOKEN}")
    with urlopen(request, timeout=4) as response:
        return json.load(response)


def _github_json(path):
    return github_json(PROJECT_REPOSITORY, path)


def _dated_sha(sha, timestamp):
    match = re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", timestamp or "")
    return f"{match[0]} ({sha[:12]})" if match else sha[:12]


def source_sha(source):
    parsed = urlsplit(source)
    if source.startswith("github:cheirekov/nix2office/"):
        current = parsed.path.rsplit("/", 1)[-1]
    elif parsed.scheme.startswith("git+"):
        current = parse_qs(parsed.query).get("rev", [""])[0]
    else:
        current = ""
    return current if SHA.fullmatch(current) else None


def _compare(current, latest):
    try:
        return _github_json(f"/compare/{current}...{latest}?per_page=1")
    except (OSError, ValueError, TypeError):
        return {}


def checked_update(source, *, include_previous=False):
    """Offer recent successful main commits related to the selected Git history."""
    current = source_sha(source)
    if not current:
        return UpdateCheck("Автоматичното сравнение е налично за ревизии от Nix2office.")
    try:
        runs = _github_json("/actions/workflows/checks.yml/runs?branch=main&event=push&status=success&per_page=10")
        if not runs["workflow_runs"]:
            return UpdateCheck("Няма публикувана успешна проверка на main.")
        dated = {}
        for run in runs["workflow_runs"]:
            sha = run.get("head_sha", "")
            if (SHA.fullmatch(sha) and run.get("head_branch") == "main" and run.get("event") == "push"
                    and run.get("status") == "completed" and run.get("conclusion") == "success"):
                dated.setdefault(sha, (run.get("head_commit") or {}).get("timestamp") or "")
        if not dated:
            return UpdateCheck("Резултатът от CI не отговаря на условията за обновяване.")
        candidates = [sha for sha in dated if sha != current]
        if not include_previous and next(iter(dated)) == current:
            candidates = []
        with ThreadPoolExecutor(max_workers=4) as executor:
            comparisons = list(executor.map(lambda sha: _compare(current, sha), candidates))
        current_date = dated.get(current, "")
        newer, previous = [], []
        relations = dict(zip(candidates, comparisons, strict=True))
        latest = next(iter(dated))
        latest_is_ahead = relations.get(latest, {}).get("status") == "ahead"
        for sha, comparison in relations.items():
            current_date = current_date or comparison.get("base_commit", {}).get("commit", {}).get("committer", {}).get("date", "")
            option = RevisionOption(public_revision(sha), _dated_sha(sha, dated[sha]))
            if latest_is_ahead and comparison.get("status") == "ahead":
                newer.append(option)
            elif include_previous and comparison.get("status") == "behind":
                previous.append(option)
        base = RevisionOption(source, _dated_sha(current, current_date))
        if newer:
            return UpdateCheck(f"Проверено обновяване · {base.label} → {newer[0].label}",
                               newer[0].source, tuple(newer), tuple(previous), base)
        if current == latest:
            message = f"Използваш последната проверена ревизия · {base.label}"
        elif not any(comparisons):
            message = "Проверката за обновяване е недостъпна. Можеш да продължиш с текущата ревизия."
        else:
            message = "Няма потвърдена по-нова ревизия в същата Git история."
        return UpdateCheck(message, previous=tuple(previous), current=base)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return UpdateCheck("Проверката за обновяване е недостъпна. Можеш да продължиш с текущата ревизия.")


def public_revision(value):
    rev = value.strip()
    if not SHA.fullmatch(rev):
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
    def __init__(self, source, nixpkgs=None):
        self.source = source
        self.nixpkgs_override = nixpkgs

    @cached_property
    def metadata(self):
        return nix_json(["flake", "metadata", "--json", self.source])

    @cached_property
    def label(self):
        sha = source_sha(self.source)
        if not sha:
            return self.source
        try:
            stamp = self.metadata["lastModified"]
            return _dated_sha(sha, datetime.fromtimestamp(stamp, timezone.utc).date().isoformat())
        except (ConfigError, KeyError, ValueError, TypeError, OSError, OverflowError):
            return sha[:12]

    @cached_property
    def base(self):
        lock = self.metadata["locks"]
        ref = self.nixpkgs
        node = lock["nodes"][lock["root"]]["inputs"]["nixpkgs"]
        record = lock["nodes"][node]
        branch = record.get("original", {}).get("ref")
        # Tarball sources have no channel ref. The precise URL is still useful.
        if not (branch and ref.startswith("github:")):
            return ref
        date = datetime.fromtimestamp(self.nixpkgs_timestamp, timezone.utc).date().isoformat()
        return f"{branch} · {_dated_sha(ref.rsplit('/', 1)[-1], date)}"

    @cached_property
    def nixpkgs(self):
        return self.nixpkgs_override or locked_nixpkgs(self.metadata["locks"])

    @cached_property
    def nixpkgs_timestamp(self):
        if self.nixpkgs_override:
            return nix_json(["flake", "metadata", "--json", self.nixpkgs_override])["lastModified"]
        lock = self.metadata["locks"]
        return lock["nodes"][lock["nodes"][lock["root"]]["inputs"]["nixpkgs"]]["locked"]["lastModified"]

    def versions(self, machine):
        if machine["role"] == "thin":
            return {}
        apps = machine["apps"]
        easytier = [name for name in ("easytier", "easytier-gui") if machine["vpn"][name.replace("-", "_")]]
        options = {
            "browser": apps["browser"], "office": apps["office"], "artcraft": apps["artcraft"],
            "pdfEditor": apps["pdf_editor"], "extra": apps["extra"], "packages": [],
            "upstreamPins": apps.get("upstream_pins", {}),
        }
        # Use the same package selection as the NixOS module, including the
        # localized LibreOffice wrapper and custom Craft packages.
        return nix_json(["eval", "--impure", "--json", "--expr", f'''
          let
            project = builtins.getFlake {json.dumps(self.source)};
            pkgs = import {f'(builtins.getFlake {json.dumps(self.nixpkgs_override)})' if self.nixpkgs_override else 'project.inputs.nixpkgs'} {{
              system = "x86_64-linux";
              config.allowUnfree = true;
            }};
            apps = builtins.fromJSON {json.dumps(json.dumps(options))};
            selected = import (project.outPath + "/lib/applications.nix") {{ inherit pkgs apps; }};
            packages = selected.officePackages
              ++ selected.artcraftPackages ++ selected.pdfPackages ++ selected.extraPackages
              ++ pkgs.lib.optional {str(apps["nextcloud"]).lower()} pkgs.nextcloud-client
              ++ map (name: import (project.outPath + "/packages/${{name}}.nix") {{
                inherit pkgs; pins = apps.upstreamPins;
              }}) (builtins.filter (name: builtins.pathExists (project.outPath + "/packages/${{name}}.nix"))
                (builtins.fromJSON {json.dumps(json.dumps(easytier))}));
          in builtins.listToAttrs (map (p: {{
            name = p.pname or (pkgs.lib.getName p);
            value = p.version or (pkgs.lib.getVersion p);
          }}) packages) // {{ ${{apps.browser}} = selected.browser.package.version; }}
        '''])


def revision_report(candidate, machine, *, previous=None, before=None):
    lines = [f"Ревизия на Nix2office · {candidate.source}"]
    if previous is not None and previous.source != candidate.source:
        lines.append(f"Предишна ревизия на Nix2office · {previous.source}")
    try:
        lines.append(f"Системна база: {candidate.base}")
    except (ConfigError, KeyError, TypeError):
        lines.append("Системна база: метаданните са недостъпни.")
    if previous is not None and (previous.source, previous.nixpkgs_override) != (candidate.source, candidate.nixpkgs_override):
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
