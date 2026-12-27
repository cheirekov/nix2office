"""Office and Hybrid software selection against the chosen deployment revision."""
from functools import cached_property
import json
import re
import subprocess
from urllib.parse import urlencode

from .config import CATALOG, PACKAGE_ATTR, ConfigError, managed_app_route, toml_value
from .tui import Section, choose_section


NIX = ["nix", "--option", "builders", ""]
# machine.toml key -> module option, for settings added after the first release.
VPN_CAPABILITIES = {
    "tailscale_auth_key": "tailscaleAuthKey",
    "wireguard_addresses": "wireguardAddresses",
    "wireguard_dns": "wireguardDns",
    "wireguard_mtu": "wireguardMtu",
    "wireguard_public_key": "wireguardPublicKey",
    "wireguard_endpoint": "wireguardEndpoint",
    "wireguard_allowed_ips": "wireguardAllowedIps",
    "wireguard_keepalive": "wireguardKeepalive",
    "wireguard_autoconnect": "wireguardAutoconnect",
    "wireguard_preshared_key": "wireguardPresharedKey",
}
BUILD_HEADING = re.compile(r"(?:this derivation|these \d+ derivations) will be built:")
PACKAGE_INFO = """
  attr:
  let
    pkg = pkgs.lib.attrByPath (pkgs.lib.splitString "." attr) null pkgs;
    result = if pkgs.lib.isDerivation pkg then builtins.seq pkg.outPath {
      inherit attr;
      name = pkgs.lib.getName pkg;
      version = pkg.version or "";
      description = pkg.meta.description or "";
      unfree = pkg.meta.unfree or false;
    } else null;
    evaluated = builtins.tryEval (builtins.deepSeq result result);
  in if evaluated.success then evaluated.value else null
"""


def nix_json(command):
    try:
        result = subprocess.run(NIX + command + ["--no-write-lock-file"],
                                capture_output=True, text=True, check=True, timeout=60)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ConfigError("Не успях да прочета каталога за избраната Nix ревизия.") from None


def planned_builds(stderr):
    """Read the derivations which `nix build --dry-run` would build locally."""
    listed, drvs = False, set()
    for line in stderr.splitlines():
        if BUILD_HEADING.fullmatch(line):
            listed = True
        elif listed and line.startswith("  "):
            drvs.add(line.strip())
        else:
            listed = False
    return drvs


def input_node(lock, node, key):
    return lock["nodes"][node]["inputs"][key]


def locked_nixpkgs(lock, *, deployment=False):
    try:
        explicit = lock["nodes"][lock["root"]]["inputs"].get("nixpkgs")
        if deployment and isinstance(explicit, str):
            return locked_nixpkgs(lock)
        node = input_node(lock, lock["root"], "nix2office") if deployment else lock["root"]
        record = lock["nodes"][input_node(lock, node, "nixpkgs")]["locked"]
        if record["type"] == "github":
            owner, repo, rev = (record[k] for k in ("owner", "repo", "rev"))
            if all(re.fullmatch(r"[A-Za-z0-9_.-]+", x) for x in (owner, repo)) and re.fullmatch(r"[0-9a-f]{40}", rev):
                return f"github:{owner}/{repo}/{rev}"
        if record["type"] == "tarball":
            url, nar_hash = record["url"], record["narHash"]
            if re.fullmatch(r"https://channels\.cyberus-linux\.com/permanent/ctrlos-[0-9a-f]{40}\.tar\.xz", url) and re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", nar_hash):
                return f"tarball+{url}?{urlencode({'narHash': nar_hash})}"
    except (KeyError, TypeError):
        pass
    raise ConfigError("Каталогът изисква поддържан, заключен системен nixpkgs input.")


def evaluate(ref, expression, *, unfree=False):
    if not unfree:
        return nix_json(["eval", "--json", f"{ref}#legacyPackages.x86_64-linux",
                         "--apply", f"pkgs: let info = {PACKAGE_INFO}; in {expression}"])
    # Flake legacyPackages refuse unfree packages; import with the module's setting.
    return nix_json(["eval", "--impure", "--json", "--expr", f'''
      let
        pkgs = import (builtins.getFlake {json.dumps(ref)}).outPath {{
          system = "x86_64-linux";
          config.allowUnfree = true;
          overlays = [ ];
        }};
        info = {PACKAGE_INFO};
      in {expression}
    '''])


def supports_packages(source):
    # Older machine adapters may ignore the field or reject it entirely.
    return nix_json(["eval", "--impure", "--json", "--expr", f'''
      let
        project = builtins.getFlake {json.dumps(source)};
        file = builtins.toFile "catalog-capability.toml" ''[apps]
        packages = ["hello"]
        '';
        accepted = builtins.tryEval ((project.lib.machineModule file {{ lib = {{}}; }}).nix2office.apps.packages or [] == ["hello"]);
      in accepted.success && accepted.value
    '''])


def require_vpn_support(source, vpn):
    # Refuse a revision whose machine adapter does not know the selected VPN settings.
    fields = {key: option for key, option in VPN_CAPABILITIES.items() if vpn.get(key)}
    if not fields:
        return
    table = "".join(f"{key} = {toml_value(vpn[key])}\n" for key in fields)
    checks = " && ".join(f"(module.nix2office.vpn.{option} or null) == sample.vpn.{key}"
                         for key, option in fields.items())
    if not nix_json(["eval", "--impure", "--json", "--expr", f'''
      let
        project = builtins.getFlake {json.dumps(source)};
        file = builtins.toFile "vpn-capability.toml" {json.dumps("[vpn]" + chr(10) + table)};
        sample = builtins.fromTOML (builtins.readFile file);
        accepted = builtins.tryEval (
          let module = project.lib.machineModule file {{ lib = {{}}; }}; in {checks});
      in accepted.success && accepted.value
    ''']):
        raise ConfigError("Избраната ревизия на Nix2office не приема настройките "
                          + ", ".join(f"vpn.{key}" for key in fields)
                          + ". Избери по-нова ревизия от „Обновяване“.")


def require_agent_support(source, mode):
    """Refuse a revision that would build the machine without its agent."""
    if mode == "off":
        return
    if not nix_json(["eval", "--impure", "--json", "--expr", f'''
      let
        project = builtins.getFlake {json.dumps(source)};
        file = builtins.toFile "agent-capability.toml" {json.dumps(f'[agent]{chr(10)}mode = "{mode}"{chr(10)}')};
        accepted = builtins.tryEval (
          let module = project.lib.machineModule file {{ lib = {{}}; }}; in module.nix2office.agent.mode or null == "{mode}");
      in accepted.success && accepted.value
    ''']):
        raise ConfigError("Избраната ревизия на Nix2office не познава nixagent и би го премахнала от машината. "
                          "Избери по-нова ревизия от „Обновяване“ или изключи агента.")


class SoftwareCatalog:
    def __init__(self, source, nixpkgs=None, *, unfree=True):
        self.source = source
        self.nixpkgs_override = nixpkgs
        # False only for a deployment flake in which unfree packages cannot be allowed.
        self.unfree = unfree

    @cached_property
    def nixpkgs(self):
        return self.nixpkgs_override or locked_nixpkgs(nix_json(["flake", "metadata", "--json", self.source]).get("locks", {}))

    def search(self, query):
        words = query.casefold().split()
        if not words or len(query) > 100:
            return []
        found = []
        for key, entry in CATALOG.items():
            description = f'{entry["category"]} · {entry["label"]}'
            if all(word in f'{key} {description.casefold()} {entry["keywords"]}' for word in words):
                found.append((key, description, "extra"))
        if not all(re.fullmatch(PACKAGE_ATTR, word) for word in words) or len(query) < 2:
            return found
        # Filter attribute names before evaluating package outputs. The pilot also
        # accepts exact nested paths, without recursively evaluating package sets.
        tokens = " ".join(json.dumps(word) for word in words)
        exact = json.dumps(query) if re.fullmatch(PACKAGE_ATTR, query) else "null"
        rows = evaluate(self.nixpkgs, f"""
          let
            query = [ {tokens} ];
            names = builtins.attrNames pkgs;
            matches = builtins.filter (name: builtins.all
              (word: pkgs.lib.hasInfix word (pkgs.lib.toLower name)) query) names;
            exact = {exact};
            wanted = pkgs.lib.take 80 (pkgs.lib.unique (
              pkgs.lib.optional (exact != null) exact ++
              builtins.filter (name: pkgs.lib.hasPrefix (builtins.head query) (pkgs.lib.toLower name)) matches
              ++ matches
            ));
          in pkgs.lib.take 20 (builtins.filter (row: row != null) (map info wanted))
        """, unfree=self.unfree)
        for row in rows:
            attr = row["attr"]
            if attr not in CATALOG and re.fullmatch(PACKAGE_ATTR, attr):
                route = managed_app_route(attr, row["name"])
                license_note = "unfree · " if row.get("unfree") else ""
                description = f'{attr} {row["version"]} · {license_note}{" ".join(row["description"].split())}'
                found.append((attr, description + (f" · Настройка: {route}" if route else ""),
                              "managed" if route else "packages"))
        if not any(row[0] == query for row in found) and re.fullmatch(PACKAGE_ATTR, query):
            if route := managed_app_route(query):
                found.insert(0, (query, f"{query} · Настройка: {route}", "managed"))
        return found

    def check_packages(self, attrs, *, ref=None, required=True):
        if not attrs:
            return {}
        values = " ".join(json.dumps(attr) for attr in attrs)
        rows = evaluate(ref or self.nixpkgs, f"map info [ {values} ]", unfree=self.unfree)
        versions = {}
        for attr, row in zip(attrs, rows, strict=True):
            route = managed_app_route(attr, row["name"] if row else "")
            if required and route:
                raise ConfigError(f"apps.packages: {attr}: използвай «{route}».")
            if required and row is None:
                raise ConfigError(f"apps.packages: {attr}: пакетът липсва или е блокиран в избраната ревизия.")
            if row:
                versions[attr] = row["version"]
        return versions

    def uncached_packages(self, attrs):
        """Return the selected packages without a ready build, without building anything."""
        if not attrs:
            return []
        values = " ".join(json.dumps(attr) for attr in attrs)
        drvs = evaluate(self.nixpkgs, f"""map (attr:
          (pkgs.lib.attrByPath (pkgs.lib.splitString "." attr) null pkgs).drvPath
        ) [ {values} ]""", unfree=self.unfree)
        try:
            result = subprocess.run(
                NIX + ["build", "--dry-run", "--no-link", "--impure", *(f"{drv}^*" for drv in drvs)],
                capture_output=True, text=True, check=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            raise ConfigError("Проверката за готови build-ове не успя.") from None
        # Without its cache Nix reports every missing path as a local build.
        if "unable to download" in result.stderr or "disabling binary cache" in result.stderr:
            raise ConfigError("Проверката за готови build-ове не успя: кешът е недостъпен.")
        planned = planned_builds(result.stderr)
        return [attr for attr, drv in zip(attrs, drvs, strict=True) if drv in planned]


def missing_builds(catalog, attrs):
    """Return the packages that need a local build and the note to show for them."""
    try:
        missing = catalog.uncached_packages(attrs)
    except ConfigError as error:
        return [], f"{error} Продължавам без нея."
    if not missing:
        return [], ""
    return missing, (f'Няма готов build за: {", ".join(missing)}. Ще се изгради локално. '
                     "Това може да е бавно или да спре с грешка.")


def package_delta(before, after):
    return ([name for name in after if name not in before],
            [name for name in before if name not in after])


def show_package_changes(catalog, lock_path, previous, selected, *, changes_only=False):
    if not previous and not selected:
        return
    versions = catalog.check_packages(selected)
    old_versions = {}
    kept = [attr for attr in previous if attr in versions]
    if kept and lock_path.is_file():
        try:
            old_ref = locked_nixpkgs(json.loads(lock_path.read_text()), deployment=True)
            old_versions = versions if old_ref == catalog.nixpkgs else catalog.check_packages(kept, ref=old_ref, required=False)
        except (ConfigError, OSError, ValueError):
            print("Предишните версии не могат да се прочетат. Показвам версиите от избрания pin.")
    added, removed = package_delta(previous, selected)
    for attr in added:
        print(f"+ Добавяне: {attr} {versions[attr]}")
    for attr in removed:
        print(f"− Премахване: {attr}")
    for attr in kept:
        version = versions[attr]
        if attr in old_versions and old_versions[attr] != version:
            print(f"Обновяване: {attr} {old_versions[attr]} → {version}")
        elif not changes_only:
            print(f"Пакет в следващия build: {attr} {version}")


EXTRAS_DRAFT = "Допълнителни програми (Space за избор; може без отметки):"
PACKAGES_DRAFT = "Запази избраните пакети от nixpkgs (Space за премахване):"


def choose_software(machine, q, catalog, *, restore_draft=False):
    """Edit the two package lists as one section, then accept or discard them."""
    ui = getattr(q, "q", q)
    selected = {group: list(machine["apps"][group]) for group in ("extra", "packages")}
    if restore_draft:
        for group, question in (("extra", EXTRAS_DRAFT), ("packages", PACKAGES_DRAFT)):
            saved = q.answers.get(question)
            if isinstance(saved, list):
                selected[group] = list(dict.fromkeys(
                    attr for attr in saved if isinstance(attr, str) and (
                        attr in CATALOG if group == "extra"
                        else re.fullmatch(PACKAGE_ATTR, attr) and not managed_app_route(attr)
                    )
                ))
    recommendations = sorted(CATALOG, key=lambda attr: (
        machine["profile"] == "light" and not CATALOG[attr]["light_profile"],
        CATALOG[attr]["category"], CATALOG[attr]["label"].casefold(),
    ))
    previous_details = ui.details
    before = machine["apps"]["extra"] + machine["apps"]["packages"]
    status = ""
    query = ""
    default = "recommended"

    def choices_for(rows):
        return [ui.Choice(label, value=(attr, group), checked=attr in selected[group])
                for attr, label, group in rows]

    try:
        while True:
            current = selected["extra"] + selected["packages"]
            summary = ", ".join(current)
            added, removed = package_delta(before, current)
            changes = [f"+ {name}" for name in added] + [f"− {name}" for name in removed]
            entries = [
                Section("recommended", "Подбрани програми", "Категории и препоръки за избрания профил."),
                Section("selected", "Текущ избор", summary or "Още няма избрани допълнителни програми."),
                Section("done", "Запази избора", "\n".join(changes) or "Няма промени в избора."),
            ]
            if catalog:
                entries.insert(1, Section("search", "Търсене в nixpkgs",
                                          "Име на пакет, точен атрибут или дума от подбрания каталог."))
            screen = choose_section("Допълнителни програми",
                                    status or (", ".join(changes) if changes else f"Избрани пакети · {len(current)}"),
                                    entries, default=default, shortcut=("done", "Запази"))
            if screen is None:
                if not changes:
                    return False
                screen = choose_section("Запазване на избора", "Има непотвърдени промени в каталога.", [
                    Section("done", "Запази избора", "\n".join(changes)),
                    Section("discard", "Отхвърли промените"),
                ], default="done")
                if screen == "discard":
                    return False
                if screen is None:
                    continue
            if screen == "done":
                machine["apps"].update(selected)
                if restore_draft:
                    q.remember(EXTRAS_DRAFT, selected["extra"])
                    q.remember(PACKAGES_DRAFT, selected["packages"])
                return True
            default = screen
            status = ""
            ui.details = ""
            if screen == "recommended":
                rows = [(attr, f'{CATALOG[attr]["category"]} · {CATALOG[attr]["label"]}'
                         + (" · Подходящо за Light" if machine["profile"] == "light" and CATALOG[attr]["light_profile"] else ""),
                         "extra") for attr in recommendations]
                chosen = ui.checkbox("Отбележи подбраните програми", choices=choices_for(rows)).ask()
                if chosen is not None:
                    attrs = [attr for attr, _ in chosen]
                    selected["extra"] = ([attr for attr in selected["extra"] if attr in attrs]
                                         + [attr for attr in attrs if attr not in selected["extra"]])
            elif screen == "selected":
                rows = [(attr, CATALOG[attr]["label"], "extra") for attr in selected["extra"]]
                rows += [(attr, attr, "packages") for attr in selected["packages"]]
                if not rows:
                    status = "Текущият избор е празен."
                    continue
                chosen = ui.checkbox("Махни отметката за премахване", choices=choices_for(rows)).ask()
                if chosen is not None:
                    for group in selected:
                        selected[group] = [attr for attr in selected[group] if (attr, group) in chosen]
            elif screen == "search":
                value = ui.text("Име на пакет или задача", default=query).ask()
                if not value or not value.strip():
                    continue
                query = value.strip()
                try:
                    results = catalog.search(query)
                    hidden_unfree = not catalog.unfree
                except ConfigError as error:
                    status = str(error)
                    continue
                if not results:
                    status = "Няма съвпадения. Пробвай с по-кратко име на пакет."
                    if hidden_unfree:
                        status += " Unfree пакетите са скрити: добави nixpkgs.config.allowUnfree = true във flake.nix."
                    continue
                available = [(attr, label, group) for attr, label, group in results if group != "managed"]
                managed = [label for _, label, group in results if group == "managed"]
                if not available:
                    status = managed[0]
                    continue
                notes = managed + (["Unfree пакетите са скрити: добави nixpkgs.config.allowUnfree = true във flake.nix."]
                                   if hidden_unfree else [])
                if notes:
                    ui.details = "\n".join(notes)
                chosen = ui.checkbox("Отбележи пакетите, които да останат в избора", choices=choices_for(available)).ask()
                if chosen is not None:
                    for attr, _, group in available:
                        if (attr, group) not in chosen and attr in selected[group]:
                            selected[group].remove(attr)
                    for attr, group in chosen:
                        if attr not in selected[group]:
                            selected[group].append(attr)
                    default = "done"
    finally:
        ui.details = previous_details
