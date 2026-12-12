"""Office and Hybrid software selection against the chosen deployment revision."""
from functools import cached_property
import json
import re
import subprocess

from .config import CATALOG, PACKAGE_ATTR, ConfigError, managed_app_route


NIX = ["nix", "--option", "builders", ""]
PACKAGE_INFO = """
  attr:
  let
    pkg = pkgs.lib.attrByPath (pkgs.lib.splitString "." attr) null pkgs;
    result = if pkgs.lib.isDerivation pkg then builtins.seq pkg.outPath {
      inherit attr;
      name = pkgs.lib.getName pkg;
      version = pkg.version or "";
      description = pkg.meta.description or "";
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


def input_node(lock, node, key):
    return lock["nodes"][node]["inputs"][key]


def locked_nixpkgs(lock, *, deployment=False):
    try:
        node = input_node(lock, lock["root"], "nix2office") if deployment else lock["root"]
        record = lock["nodes"][input_node(lock, node, "nixpkgs")]["locked"]
        owner, repo, rev = (record[k] for k in ("owner", "repo", "rev"))
        if record["type"] == "github" and all(re.fullmatch(r"[A-Za-z0-9_.-]+", x) for x in (owner, repo)) and re.fullmatch(r"[0-9a-f]{40}", rev):
            return f"github:{owner}/{repo}/{rev}"
    except (KeyError, TypeError):
        pass
    raise ConfigError("Каталогът изисква заключена GitHub ревизия за системния nixpkgs input.")


def evaluate(ref, expression):
    return nix_json(["eval", "--json", f"{ref}#legacyPackages.x86_64-linux",
                     "--apply", f"pkgs: let info = {PACKAGE_INFO}; in {expression}"])


class SoftwareCatalog:
    def __init__(self, source):
        self.source = source

    @cached_property
    def nixpkgs(self):
        return locked_nixpkgs(nix_json(["flake", "metadata", "--json", self.source]).get("locks", {}))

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
        """)
        for row in rows:
            attr = row["attr"]
            if attr not in CATALOG and re.fullmatch(PACKAGE_ATTR, attr):
                route = managed_app_route(attr, row["name"])
                description = f'{attr} {row["version"]} · {" ".join(row["description"].split())}'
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
        rows = evaluate(ref or self.nixpkgs, f"map info [ {values} ]")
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


def show_package_changes(catalog, lock_path, previous, selected):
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
    for attr in previous:
        if attr not in versions:
            print(f"Премахване: {attr}")
    for attr, version in versions.items():
        if attr not in previous:
            print(f"Добавяне: {attr} {version}")
        elif attr in old_versions and old_versions[attr] != version:
            print(f"Обновяване: {attr} {old_versions[attr]} → {version}")
        else:
            print(f"Пакет в следващия build: {attr} {version}")


def choose_software(machine, q, ask, catalog):
    apps = machine["apps"]
    recommended = sorted(CATALOG, key=lambda key: (
        machine["profile"] == "light" and not CATALOG[key]["light_profile"], CATALOG[key]["category"]
    ))
    apps["extra"] = ask(q.checkbox("Допълнителни програми (Space за избор; може без отметки):", choices=[
        q.Choice(f'{CATALOG[key]["category"]} · {CATALOG[key]["label"]}', value=key,
                 checked=key in apps["extra"]) for key in recommended
    ]))
    if machine["role"] == "thin" or not catalog:
        return
    draft = getattr(q, "answers", {})
    package_step = "Запази избраните пакети от nixpkgs (Space за премахване):"
    previous = draft.get(package_step)
    if not isinstance(previous, list):
        previous = []
    for attr in previous:
        if isinstance(attr, str) and re.fullmatch(PACKAGE_ATTR, attr) and not managed_app_route(attr) and attr not in apps["packages"]:
            apps["packages"].append(attr)
    if apps["packages"]:
        apps["packages"] = ask(q.checkbox(package_step, choices=[
            q.Choice(attr, value=attr, checked=True) for attr in apps["packages"]
        ]))
    # Free-text searches are transient; only the chosen attributes belong in a draft.
    search_ui = getattr(q, "q", q)
    notice = getattr(search_ui, "notice", print)
    while ask(search_ui.confirm("Търси допълнителна програма в nixpkgs?", default=False)):
        query = ask(search_ui.text("Име на пакет или задача (напр. mousepad, електронна поща):")).strip()
        if not query:
            break
        try:
            found = catalog.search(query)
        except ConfigError as error:
            notice(str(error))
            break
        if not found:
            notice("Няма съвпадения. Пробвай с по-кратко име на пакет.")
            continue
        chosen = ask(search_ui.select("Избери резултат:", choices=[
            search_ui.Choice(label, value=(attr, group), disabled="използвай съответното меню" if group == "managed" else None)
            for attr, label, group in found
        ] + [search_ui.Choice("Назад", value=False)]))
        if chosen:
            attr, group = chosen
            if attr in apps[group]:
                notice(f"{attr} вече е избран.")
            else:
                apps[group].append(attr)
                if hasattr(q, "remember"):
                    question = package_step if group == "packages" else "Допълнителни програми (Space за избор; може без отметки):"
                    q.remember(question, apps[group])
                notice(f"Добавено: {attr}")
