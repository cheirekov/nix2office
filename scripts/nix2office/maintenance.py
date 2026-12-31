"""Build and explicitly apply an existing private deployment. Never invokes disko."""
import argparse
from contextlib import ExitStack, nullcontext, redirect_stdout, suppress
from copy import deepcopy
import getpass
from io import StringIO
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
import tomllib

from .agent import configured
from .config import (
    OPTIONAL_VPN_KEYS, ConfigError, as_recorded, enable_standard_extras, load_machine, missing_standard_extras,
    toml_value, validate_machine,
)
from .deployment import (
    PreparationError, _write, allow_unfree, check_destination, pinned_source, prepare,
    prepare_agent, prepare_easytier_secret, prepare_rdp_secret, prepare_rustdesk_secret,
    prepare_tailscale_secret, prepare_wireguard_secret, summary,
    wireguard_secret_action,
)
from .editors import edit_applications, edit_desktop, edit_files, edit_hardware, files_summary
from .revisions import Revision, UpdateCheck, checked_update, pick_explicit_revision, revision_report, source_sha
from .software import (SoftwareCatalog, choose_software, missing_builds, package_delta, require_agent_support, require_vpn_support,
                       show_package_changes, supports_packages)
from .ssh_keys import agent_keys, fingerprint
from .thin_client import edit_connections
from .tui import Section, TerminalMenus, choose_section, copy_with_progress, dashboard_session, plain_output, transfer_size
from .upstream import check_updates, require_upstream_pins, required_upstream, selected_packages
from .wireguard import pending_imports, restore_imports
from .system_updates import check_system_update, pin_system, system_pin


SOURCE_LINE = re.compile(r'^([ \t]*inputs\.nix2office\.url\s*=\s*)("(?:[^"\\\n]|\\.)*")(\s*;)', re.M)
EDITABLE = {
    "apps": ("browser", "office", "artcraft", "pdf_editor", "nextcloud", "extra", "packages", "upstream_pins"),
    "fonts": ("office_fallbacks", "microsoft_core"),
    "remote_support": ("mode", "id_server", "relay_server", "public_key", "ip_whitelist", "direct_ip_access"),
    "tools": ("comma",),
    "keyboard": ("bulgarian",),
    "devices": ("bluetooth", "unfree_firmware"),
    "performance": ("cpu_governor",),
    "sharing": ("mode", "workgroup", "folder", "network", "read_only"),
    "vpn": ("wireguard", "tailscale", "tailscale_auth_key", "zerotier", "zerotier_networks",
            "easytier", "easytier_gui", "easytier_network", "easytier_peers", "easytier_ipv4",
            "wireguard_addresses", "wireguard_dns", "wireguard_mtu", "wireguard_public_key",
            "wireguard_endpoint", "wireguard_allowed_ips", "wireguard_keepalive", "wireguard_autoconnect",
            "wireguard_preshared_key"),
    "agent": ("mode", "connections"),
    "thin_client": ("profiles", "portals", "credentials", "redirect", "kep_provider", "usb_storage",
                    "allow_other_account", "allow_personal_connections", "fullscreen",
                    "unicode_keyboard", "gfx", "startup", "startup_profile",
                    "native_clients", "aws_workspaces"),
}


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def remote(ssh, command, **kwargs):
    return run(ssh + [command], **kwargs)


AGENT_BUSY = 75
TARGET = re.compile(r'admin@[A-Za-z0-9][A-Za-z0-9.-]*')
SYSTEM_PATH = re.compile(r'/nix/store/[a-z0-9]{32}-nixos-system-[A-Za-z0-9.+_-]+')


def transfer(system, ssh, password, screen=None):
    def status(message):
        if screen:
            screen.status(message)
        else:
            print(message, flush=True)

    execute = screen.run if screen else run
    status('Проверка кои store paths липсват на машината…')
    paths = execute(['nix-store', '-qR', str(system)], capture_output=True, text=True).stdout.splitlines()
    missing = []
    for start in range(0, len(paths), 128):
        missing += execute(ssh + ['nix-store --check-validity --print-invalid ' + shlex.join(paths[start:start+128])],
                           capture_output=True, text=True).stdout.splitlines()
    if not missing:
        message = 'Трансфер: 0 B · всички store paths вече са на машината.'
        status(message)
        return message
    label = f'Прехвърляне на {len(missing)} липсващи store paths'
    status(label + '…')
    started = monotonic()
    # The password is one hidden input line; it is never an argument, file or log.
    command = "sudo -k -S -p '' -- bash -o pipefail -c " + shlex.quote('gzip -d | nix-store --import')
    with TemporaryFile() as errors, ExitStack() as processes:
        def start(argv, **kwargs):
            process = processes.enter_context(subprocess.Popen(argv, stderr=errors, **kwargs))
            processes.callback(lambda: process.terminate() if process.poll() is None else None)
            return process

        exporter = start(['nix-store', '--export', *missing], stdout=subprocess.PIPE)
        compressor = start(['gzip', '-1'], stdin=exporter.stdout, stdout=subprocess.PIPE)
        exporter.stdout.close()
        importer = start(ssh + [command], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        try:
            importer.stdin.write((password + '\n').encode())
            importer.stdin.flush()
            sent = copy_with_progress(compressor.stdout, importer.stdin,
                                      lambda message: status(f'{label} · {message}'),
                                      interval=0.5 if screen else 15)
            importer.stdin.close()
            status(f'{label} · {transfer_size(sent)} · изчакване на отдалечения import…')
            codes = [importer.wait(), compressor.wait(), exporter.wait()]
        except BrokenPipeError:
            with suppress(BrokenPipeError):
                importer.stdin.close()
            codes = [1]
        if any(codes):
            errors.seek(0, os.SEEK_END)
            errors.seek(max(0, errors.tell() - 8192))
            raise PreparationError('Прехвърлянето спря преди активация.\n'
                                   + plain_output(errors.read().decode(errors='replace')).strip())
    elapsed = monotonic() - started
    duration = f'{elapsed:.1f} s' if elapsed >= 1 else 'под 1 s'
    return f'Трансфер: {len(missing)} store paths · {transfer_size(sent)} (gzip) · {duration}.'


def render_machine(original, changes):
    raw = tomllib.loads(original)
    if not changes:
        return original
    # Keep untouched tables verbatim for assistant-generated TOML. Verify the
    # result against the complete typed document, including absent fields.
    updated = original
    for section, fields in changes.items():
        if section == "boot_splash":
            raw[section] = fields
            pattern = r"^boot_splash[ \t]*=[^#\n]*(#[^\n]*)?(?:\n|\Z)"
            assignment = f"boot_splash = {toml_value(fields)}"
            updated, count = re.subn(pattern, lambda match: assignment + "  " + (match[1] or "") + "\n",
                                    updated, count=1, flags=re.M)
            if not count:
                updated = assignment + "\n" + updated
            continue
        if section == "agent" and fields.get("mode") == "off":
            # Older pinned revisions reject the section itself.
            raw.pop("agent", None)
            updated = re.sub(r"^\[agent\][^\n]*\n.*?(?=^\[|\Z)", "", updated, count=1, flags=re.M | re.S)
            continue
        table = raw.setdefault(section, {})
        table.update(fields)
        if section == "apps" and fields.get("packages") == []:
            # An absent empty setting also works with pre-catalog adapters.
            del table["packages"]
        if section == "agent" and not table.get("connections"):
            # Older pinned revisions reject the key.
            table.pop("connections", None)
        if section == "vpn":
            for key, value in fields.items():
                if key in OPTIONAL_VPN_KEYS and not value:
                    del table[key]
        pattern = rf"^\[{section}\][ \t]*(?:\#[^\n]*)?\n(.*?)(?=^\[|\Z)"
        match = re.search(pattern, updated, flags=re.M | re.S)
        if match is None:
            assignments = "".join(f"{key} = {toml_value(value)}\n" for key, value in table.items())
            updated += f"\n[{section}]\n{assignments}"
            continue
        body = match[1]
        for key in fields:
            line = rf"^[ \t]*{key}[ \t]*=[^#\n]*(#[^\n]*)?(?:\n|\Z)"
            assignment = f"{key} = {toml_value(table[key])}" if key in table else ""
            def replace(existing):
                comment = existing[1] or ""
                return "  ".join(filter(None, (assignment, comment))) + "\n" if assignment or comment else ""
            body, count = re.subn(line, replace, body, count=1, flags=re.M)
            if not count and assignment:
                body = assignment + "\n" + body
        start, end = match.span(1)
        updated = updated[:start] + body + updated[end:]
    try:
        if tomllib.loads(updated) == raw:
            return updated
    except tomllib.TOMLDecodeError:
        pass
    # Valid hand-written TOML can use inline tables or dotted keys.
    return "".join(f"{key} = {toml_value(value)}\n" for key, value in raw.items())


def write_standard_extras(deployment):
    """Turn on the standard extras of a saved deployment. Return whether it changed."""
    flake_path = deployment / "flake.nix"
    flake = flake_path.read_text(encoding="utf-8") if flake_path.is_file() else ""
    allowed = allow_unfree(flake)
    flake_changed = allowed not in (None, flake)
    if flake_changed:
        _write(flake_path, allowed)
    path = deployment / "machine.toml"
    original = path.read_text(encoding="utf-8")
    changes = missing_standard_extras(tomllib.loads(original))
    if changes:
        _write(path, render_machine(original, changes))
    return bool(changes) or flake_changed


def review(before, after, source, selected_source, catalog, lock_path, new_rustdesk_secret, new_rdp_secret=False, *,
           adds_unfree=False, new_easytier_secret=False, new_tailscale_secret=False,
           wireguard_secret="", new_agent=False):
    changes = {}
    if after["role"] != "thin":
        print("Приложения за добавяне, премахване и обновяване")
        added, removed = package_delta(before["apps"]["extra"], after["apps"]["extra"])
        package_added, package_removed = package_delta(before["apps"]["packages"], after["apps"]["packages"])
        for attr in added:
            print(f"+ Добавяне: {attr}")
        for attr in removed:
            print(f"− Премахване: {attr}")
        show_package_changes(catalog, lock_path, before["apps"]["packages"], after["apps"]["packages"],
                             changes_only=True)
        if not (added or removed or package_added or package_removed):
            print("Няма добавени или премахнати пакети от каталога.")
    print("\nНастройки за следващия build")
    for section, fields in EDITABLE.items():
        for key in fields:
            old, new = before[section][key], after[section][key]
            if old != new:
                changes.setdefault(section, {})[key] = new
                print(f"  {section}.{key}: {toml_value(old)} → {toml_value(new)}")
    if before["boot_splash"] != after["boot_splash"]:
        changes["boot_splash"] = after["boot_splash"]
        print(f'  boot_splash: {toml_value(before["boot_splash"])} → {toml_value(after["boot_splash"])}')
    if selected_source != source:
        print(f"  Nix2office pin: {source} → {selected_source}")
    if adds_unfree:
        print("  flake.nix: разрешаване на unfree пакетите (nixpkgs.config.allowUnfree = true)")
    if new_rustdesk_secret:
        print("  rustdesk.yaml: създаване на криптирана RustDesk парола")
    if new_rdp_secret:
        print("  rdp.yaml: създаване на криптирана RDP парола")
    if new_easytier_secret:
        print("  easytier.yaml: създаване на криптирана тайна на EasyTier мрежата")
    if new_tailscale_secret:
        print("  tailscale.yaml: създаване на криптиран Tailscale auth key")
    if wireguard_secret:
        print(f"  wireguard.yaml: {wireguard_secret} на криптираните WireGuard ключове")
    if new_agent:
        print("  nixagent.json и nixagent.yaml: импорт на адреса и криптиран код или покана за управлението")
    if before["agent"]["mode"] != "off" and after["agent"]["mode"] == "off":
        print("  Агентът ще бъде премахнат. Машината повече няма да се вижда в управлението.")
    if not changes and selected_source == source and not adds_unfree:
        print("  Няма промени в конфигурацията.")
    return changes


def reused_rdp_destinations(before, after, secret_exists):
    if not secret_exists or after["role"] == "office" or after["thin_client"]["credentials"] != "sops":
        return []

    def endpoints(machine):
        return {(p["host"], p.get("port", 3389), p["user"]) for p in machine["thin_client"]["profiles"]}

    acknowledged = endpoints(before) if before["thin_client"]["credentials"] == "sops" else set()
    return sorted(endpoints(after) - acknowledged)


def edit(deployment, revision):
    import questionary

    q = TerminalMenus(questionary, "Поддръжка")

    def ask(prompt):
        result = prompt.ask()
        if result is None:
            raise KeyboardInterrupt
        return result

    def helper_source():
        source = pinned_source(Path.cwd(), os.environ.get("NIX2OFFICE_SOURCE"))
        # A local checkout reports its commit even before it is pushed.
        try:
            Revision(source).metadata
        except ConfigError:
            raise PreparationError("Ревизията на стартирания помощник не може да се изтегли.") from None
        return source

    machine_path = deployment / "machine.toml"
    flake_path = deployment / "flake.nix"
    original_machine = machine_path.read_text(encoding="utf-8")
    try:
        raw_machine = tomllib.loads(original_machine)
    except tomllib.TOMLDecodeError:
        raise ConfigError("Cannot read machine.toml (TOMLDecodeError); check its syntax.") from None
    before = as_recorded(validate_machine(raw_machine), raw_machine)
    machine = deepcopy(before)
    original_flake = flake_path.read_text(encoding="utf-8")
    extras_enabled = enable_standard_extras(machine)
    original_system = selected_system = system_pin(original_flake)
    allowed_flake = allow_unfree(original_flake)
    unfree = allowed_flake is not None
    adds_unfree = unfree and allowed_flake != original_flake
    source_lines = list(SOURCE_LINE.finditer(original_flake))
    if len(source_lines) != 1:
        raise PreparationError("Не може да се разпознае pin-ът inputs.nix2office.url в deployment flake.")
    source_line = source_lines[0]
    try:
        source = json.loads(source_line[2])
    except json.JSONDecodeError:
        raise PreparationError("Невалиден pin в deployment flake.") from None
    if not source:
        raise PreparationError("Липсва pin в deployment flake.")
    source = pinned_source(Path.cwd(), source)
    requested_source = pinned_source(Path.cwd(), f"github:cheirekov/nix2office/{revision}") if revision else None
    selected_source = requested_source or source
    update = (UpdateCheck("Избрана е точна ревизия от командата.")
              if requested_source else checked_update(source, include_previous=True))
    capabilities = {}
    default = "overview"
    status = "За nixpkgs и Craft отвори „Обновяване“."
    if extras_enabled:
        status = "Шрифтовете и unfree firmware вече са стандартни и ще бъдат включени. F10 · преглед."
    elif adds_unfree:
        status = "Unfree пакетите ще бъдат разрешени в този deployment. F10 · преглед."

    while True:
        pin_label = "Текуща ревизия на deployment-а"
        if selected_source != source:
            pin_label = ("Последна проверена ревизия" if selected_source == update.source
                         else "Избрана ревизия")
        offers = []
        if update.source and selected_source != update.source:
            offers.append(Section("update_only", "Нова ревизия на Nix2office",
                                  "Избери проверената ревизия на проекта и прегледай системния nixpkgs."))
            if machine["role"] != "thin":
                offers.append(Section("update_apps", "Обнови и редактирай програми",
                                      "Отвори каталога на проверената ревизия на проекта."))
        selected_apps = machine["apps"]["extra"] + machine["apps"]["packages"]
        entries = [
            Section("overview", "Обобщение", f'{machine["hostname"]} · {machine["role"]} · {pin_label}'),
            *offers,
            Section("desktop", "Работна среда", f'US + BG · {machine["keyboard"]["bulgarian"]}'),
            Section("programs", "Приложения", f'{machine["apps"]["browser"]} · {machine["apps"]["office"]}'
                    + (f'\nДопълнителни · {", ".join(selected_apps)}' if selected_apps else "")),
            Section("files", "Мрежа и свързаност", files_summary(machine)),
            *([Section("connections", "Отдалечени връзки",
                       f'RDP профили · {len(machine["thin_client"]["profiles"])}')]
              if machine["role"] != "office" else []),
            Section("hardware", "Хардуер и оптимизации", "Записани хардуерни данни, firmware и CPU режим."),
            *([Section("comma", "Временни приложения",
                       "Comma · включено" if machine["tools"]["comma"] else "Comma · изключено")]
              if machine["role"] != "thin" else []),
            Section("update", "Обновяване", "Провери системния nixpkgs и избраните пакети извън nixpkgs."),
            Section("review", "Преглед и build", "Прегледай промените и потвърди локалния build"),
        ]
        if machine["role"] == "thin":
            entries = [entry for entry in entries if entry.key != "programs"]
        section = choose_section("Поддръжка", status or f'{machine["hostname"]} · {machine["role"]}',
                                 entries, default=default)
        if section is None:
            raise KeyboardInterrupt
        default = section
        status = ""
        q.section = next(entry.label for entry in entries if entry.key == section)
        q.details = ""
        draft = deepcopy(machine)
        imports = pending_imports()
        candidate = selected_source
        candidate_system = selected_system
        def catalog_editor():
            nonlocal candidate, status
            try:
                if candidate not in capabilities:
                    capabilities[candidate] = supports_packages(candidate)
                if not capabilities[candidate] and not requested_source:
                    q.notice("За търсене в nixpkgs е нужна ревизия с поддръжка на apps.packages.")
                    if ask(q.confirm("Прегледай миграция към ревизия с каталог?", default=False)):
                        target = update.source or helper_source()
                        if target not in capabilities:
                            capabilities[target] = supports_packages(target)
                        if capabilities[target]:
                            q.notice(f"Nix2office pin: {candidate} → {target}")
                            if ask(q.confirm("Избери този pin за build?", default=False)):
                                candidate = target
                        else:
                            status = "Ревизията на помощника не поддържа apps.packages."
                catalog = SoftwareCatalog(candidate, candidate_system, unfree=unfree) if capabilities[candidate] else None
                choose_software(draft, q, catalog)
            finally:
                q.details = ""

        try:
            if section == "overview":
                q.details = revision_report(Revision(candidate, candidate_system), draft)
                q.confirm("Към настройките", default=True).ask()
            elif section in ("programs", "update_apps"):
                if section == "update_apps":
                    candidate = update.source
                    default = "programs"
                edit_applications(draft, q, catalog_editor)
                if section == "update_apps":
                    status = "Избрана е проверената ревизия. F10 отваря общия преглед."
            elif section == "update_only":
                candidate = update.source
                default = "review"
                status = "Избрана е проверената ревизия. Отвори прегледа, за да видиш версиите."
            elif section == "files":
                edit_files(draft, q)
            elif section == "desktop":
                edit_desktop(draft, q)
            elif section == "hardware":
                edit_hardware(draft, q)
            elif section == "connections":
                edit_connections(draft, q)
            elif section == "comma":
                draft["tools"]["comma"] = ask(q.confirm("Comma с готов малък индекс?", default=draft["tools"]["comma"]))
            elif section == "update":
                target = requested_source or update.source
                if target is None:
                    with suppress(PreparationError):
                        target = helper_source()
                preview = target if target and candidate == source else candidate
                package_source = candidate
                package_updates = {}
                names = selected_packages(draft)
                lines = []
                current_system = new_system = None
                with q.operation("Проверка на системния nixpkgs"):
                    try:
                        current_system, new_system, message = check_system_update(Revision(candidate, candidate_system))
                    except (ConfigError, OSError, KeyError, TypeError, ValueError):
                        message = "Проверката на NixOS канала е недостъпна."
                lines.extend(("Системен nixpkgs", message, ""))
                if names:
                    try:
                        with q.operation("Проверка за обновявания извън nixpkgs"):
                            try:
                                package_updates, package_lines = check_updates(candidate, draft, names)
                            except ConfigError:
                                if preview == candidate:
                                    raise
                                package_updates, package_lines = check_updates(preview, draft, names)
                                package_source = preview
                                package_lines.insert(0, "Пакетните версии изискват първо обновяване на Nix2office.")
                    except ConfigError:
                        package_lines = ["Избери съвместима ревизия на Nix2office, за да провериш тези пакети."]
                    lines.extend(("Пакети извън nixpkgs", *package_lines, ""))
                if target is None:
                    lines.extend(("Ревизията на стартирания помощник е недостъпна за избор.", ""))
                q.details = "\n".join([
                    *lines, revision_report(Revision(preview, candidate_system), draft,
                                            previous=Revision(source, original_system), before=before),
                ])
                choices = []
                if package_updates:
                    choices.append(q.Choice("Добави обновяванията на пакетите към прегледа", value="upstream"))
                if new_system:
                    choices.insert(0, q.Choice("Добави обновяването на nixpkgs" +
                                               (" и пакетите към прегледа" if package_updates else " към прегледа"),
                                               value="system"))
                if requested_source:
                    status = "Избрана ревизия на Nix2office от командата."
                    if names or new_system:
                        choices.append(q.Choice("Запази избраните версии", value=candidate))
                else:
                    label = f"Запази избрания nixpkgs · {current_system.label}" if current_system else "Запази текущия избор"
                    choices.append(q.Choice(label, value="keep"))
                    if candidate != source:
                        choices.append(q.Choice(f"Текущ Nix2office · {(source_sha(source) or source.rsplit('/', 1)[-1])[:12]}", value=source))
                    dated_sources = {item.source for item in (*update.newer, *update.previous)}
                    choices.extend(q.Choice(f"По-нов Nix2office · {item.source.rsplit('/', 1)[-1][:12]}", value=item.source)
                                   for item in update.newer)
                    choices.extend(q.Choice(f"По-стар Nix2office · {item.source.rsplit('/', 1)[-1][:12]}", value=item.source)
                                   for item in update.previous)
                    if target and target != source and target not in dated_sources:
                        choices.append(q.Choice(f"Nix2office на помощника · {(source_sha(target) or target.rsplit('/', 1)[-1])[:12]}", value=target))
                    choices.append(q.Choice("Въведи точна Git ревизия", value="custom"))
                if choices:
                    label = "Обновяване за следващия build" if new_system or package_updates else "Ревизия за следващия build:"
                    default_choice = "system" if new_system else "upstream" if package_updates else candidate if requested_source else "keep"
                    selection = ask(q.select(label, choices=choices, default=default_choice))
                    if selection in ("system", "upstream"):
                        if selection == "system":
                            pin_system(original_flake, new_system.ref)
                            candidate_system = new_system.ref
                        if package_updates:
                            candidate = package_source
                        draft["apps"]["upstream_pins"].update(package_updates)
                        default = "review"
                        status = "Обновяванията са добавени. F10 отваря общия преглед."
                    elif selection == "custom":
                        q.details = ""
                        if explicit := pick_explicit_revision(q):
                            candidate = explicit
                    elif selection != "keep":
                        candidate = selection
            elif section == "review":
                require_upstream_pins(candidate, required_upstream(machine))
                if machine["role"] != "thin" and machine["apps"]["packages"]:
                    if candidate not in capabilities:
                        capabilities[candidate] = supports_packages(candidate)
                    if not capabilities[candidate]:
                        raise ConfigError("Избери ревизия с поддръжка на apps.packages от „Обновяване“.")
                require_vpn_support(candidate, machine["vpn"])
                require_agent_support(candidate, machine["agent"]["mode"])
                new_secret = (before["remote_support"]["mode"] != "unattended"
                              and machine["remote_support"]["mode"] == "unattended"
                              and not (deployment / "rustdesk.yaml").exists())
                uses_rdp_secret = machine["role"] != "office" and machine["thin_client"]["credentials"] == "sops"
                rdp_secret_exists = (deployment / "rdp.yaml").is_file()
                new_rdp_secret = uses_rdp_secret and not rdp_secret_exists
                new_easytier_secret = machine["vpn"]["easytier"] and not (deployment / "easytier.yaml").exists()
                new_tailscale_secret = (machine["vpn"]["tailscale_auth_key"]
                                        and not (deployment / "tailscale.yaml").exists())
                wireguard_secret = wireguard_secret_action(machine["vpn"], deployment)
                if (uses_rdp_secret and (new_rdp_secret or before["thin_client"]["credentials"] != "sops")
                        and 'sops.secrets.rdp-password' not in original_flake):
                    raise ConfigError("Този deployment flake няма RDP интеграция със SOPS. Запази интерактивен вход.")
                catalog = SoftwareCatalog(candidate, candidate_system, unfree=unfree)
                build_note = ""
                if machine["role"] != "thin" and machine["apps"]["packages"]:
                    with q.operation("Проверка за готови build-ове"):
                        missing, build_note = missing_builds(catalog, machine["apps"]["packages"])
                    if missing:
                        q.details = build_note
                        action = ask(q.select("Пакети без готов build:", choices=[
                            q.Choice("Назад", value="back"),
                            q.Choice("Премахни от избора", value="remove"),
                            q.Choice("Изгради локално", value="build"),
                        ], default="back"))
                        if action == "back":
                            status = "Build-ът не е стартиран. Изборът не е променен."
                            continue
                        if action == "remove":
                            draft["apps"]["packages"] = [attr for attr in draft["apps"]["packages"]
                                                         if attr not in missing]
                            # The removal stays in the dashboard even if the build is declined.
                            machine = validate_machine(draft)
                            build_note = ""
                report = StringIO()
                with redirect_stdout(report):
                    if build_note:
                        print(build_note + "\n")
                    changes = review(before, machine, source, candidate, catalog,
                                     deployment / "flake.lock", new_secret, new_rdp_secret,
                                     adds_unfree=adds_unfree, new_easytier_secret=new_easytier_secret,
                                     new_tailscale_secret=new_tailscale_secret,
                                     wireguard_secret=wireguard_secret,
                                     new_agent=machine["agent"]["mode"] != "off" and not configured(deployment))
                new_destinations = reused_rdp_destinations(before, machine, rdp_secret_exists)
                if new_destinations:
                    report.write("\nНови получатели на съществуващата RDP парола:\n")
                    for host, port, user in new_destinations:
                        report.write(f"  {user} @ {host}:{port}\n")
                q.details = report.getvalue() + "\n" + revision_report(
                    Revision(candidate, candidate_system), machine, previous=Revision(source, original_system), before=before,
                )
                if ask(q.confirm("Потвърди промените и стартирай локалния build?", default=False)):
                    if new_destinations:
                        q.details = "При следващо свързване тези профили ще използват сегашната парола.\n" + "\n".join(
                            f"{user} @ {host}:{port}" for host, port, user in new_destinations
                        )
                        if not ask(q.confirm("Разреши използване на същата RDP парола за тези адреси?", default=False)):
                            continue
                    break
            machine = validate_machine(draft)
            selected_source = candidate
            selected_system = candidate_system
        except KeyboardInterrupt:
            restore_imports(imports)
            status = "Отказано. Избери раздел."
        except (ConfigError, PreparationError) as error:
            restore_imports(imports)
            status = str(error)

    check_destination(deployment, update=True)
    try:
        marker = json.loads((deployment / ".nix2office.json").read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise PreparationError("Invalid .nix2office.json deployment marker.") from None
    if not isinstance(marker, dict) or marker.get("user") != machine["user"]["name"]:
        raise PreparationError("Changing the login name needs a separate migration or a new deployment; keys/passwords were not changed.")
    if (machine_path.read_text(encoding="utf-8") != original_machine
            or flake_path.read_text(encoding="utf-8") != original_flake):
        raise PreparationError("Deployment файловете са променени. Отвори отново прегледа.")
    updated_machine = render_machine(original_machine, changes)
    if new_secret:
        prepare_rustdesk_secret(machine, deployment, menus=q)
    if new_rdp_secret:
        prepare_rdp_secret(machine, deployment, menus=q)
    if new_easytier_secret:
        prepare_easytier_secret(machine, deployment, menus=q)
    if new_tailscale_secret:
        prepare_tailscale_secret(machine, deployment, menus=q)
    if machine["vpn"]["wireguard_public_key"]:
        prepare_wireguard_secret(machine, deployment, menus=q)
    prepare_agent(machine, deployment, menus=q)
    updated_flake = original_flake
    if selected_source != source:
        start, end = source_line.span(2)
        updated_flake = original_flake[:start] + json.dumps(selected_source) + original_flake[end:]
    if selected_system and selected_system != original_system:
        updated_flake = pin_system(updated_flake, selected_system)
    if adds_unfree:
        updated_flake = allow_unfree(updated_flake)
    if updated_flake != original_flake:
        _write(flake_path, updated_flake)
    if updated_machine != original_machine:
        _write(machine_path, updated_machine)
    return machine


def trusted_address(known_hosts):
    records = [line.split() for line in known_hosts.splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    if len(records) == 1 and len(records[0]) >= 3:
        address, algorithm = records[0][:2]
        if algorithm == "ssh-ed25519" and TARGET.fullmatch("admin@" + address):
            return address
    return ""


def target_command(deployment, machine, args, q, temporary):
    known = deployment / "known_hosts"
    if not known.is_file():
        raise PreparationError("Липсва .deployment/known_hosts. Провери SSH ключа на машината.")
    target, identity, agent = args.target, args.identity, args.ssh_agent
    if args.socket and not target:
        raise PreparationError("За готова SSH връзка посочи и --target admin@HOST.")
    original = known.read_text() if q else ""
    saved = trusted_address(original)
    ssh_known = known
    if q:
        ssh_known = temporary / "known_hosts"
        _write(ssh_known, original)
        q.section = "Връзка с машината"
        q.details = f'Машина: {machine["hostname"]} · SSH потребител: admin'
        if not args.socket:
            address = q.text("IP адрес или DNS име:", default=target.split("@", 1)[1] if target else saved,
                             validate=lambda value: bool(TARGET.fullmatch("admin@" + value))
                             or "Въведи IP адрес или DNS име.").ask()
            if address is None:
                return None, "", ""
            target = "admin@" + address
        if not (identity or agent or args.socket):
            public = machine["admin"]["ssh_public_key"]
            match = agent_keys().get(fingerprint(public)) if public else None
            if match:
                key, agent_socket = match
                identity = temporary / "admin.pub"
                _write(identity, key + "\n")
                agent = Path(agent_socket)
            else:
                q.details = "Записаният ключ за admin не е открит в достъпните SSH агенти."
                path = q.text("Път до SSH ключ (празно за стандартния SSH избор):").ask()
                if path is None:
                    return None, "", ""
                if path.strip():
                    identity = Path(path.strip())
    ssh = ["ssh", "-F", "/dev/null", "-o", "StrictHostKeyChecking=yes",
           "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no",
           "-o", "UserKnownHostsFile=" + str(ssh_known), "-o", "BatchMode=yes",
           "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
    if args.socket:
        ssh += ["-S", str(args.socket.expanduser().resolve())]
    if identity:
        ssh += ["-o", "IdentitiesOnly=yes", "-i", str(identity.expanduser().resolve())]
    if agent:
        ssh += ["-o", "IdentityAgent=" + str(agent.expanduser().resolve())]
    if q and saved and target != "admin@" + saved and not args.socket:
        # Keep checking the installed machine's original key at the edited address.
        ssh += ["-o", "HostKeyAlias=" + saved]
    return ssh + [target], saved, original


def apply_system(system, deployment, machine, args, q=None):
    if not (os.isatty(0) and os.isatty(2)):
        raise PreparationError("Активацията изисква интерактивен терминал.")
    with TemporaryDirectory(prefix="nix2office-maintain-") as directory:
        ssh, saved, original = target_command(deployment, machine, args, q, Path(directory))
        if ssh is None:
            return None
        with q.operation("Проверка на SSH и активната система") if q else nullcontext() as screen:
            execute = screen.run if screen else run

            def inspect(command, screen):
                options = dict(capture_output=True, text=True, stdin=subprocess.DEVNULL)
                result = screen.run(ssh + [command], **options) if screen else remote(ssh, command, **options)
                return result.stdout.strip()

            actual = inspect("test -e /etc/NIXOS && test ! -e /iso && hostname", screen)
            if actual != machine["hostname"]:
                raise PreparationError("Името на машината не съвпада. Прехвърлянето не е започнало.")
            old = inspect("readlink -f /run/current-system", screen)
            if not SYSTEM_PATH.fullmatch(old):
                raise PreparationError("Невалиден път на активната система.")
            has_agent = inspect("if test -e /etc/nixagent/source.json; then echo yes; fi", screen) == "yes"
            if q and saved and ssh[-1] != "admin@" + saved and not args.socket:
                known = deployment / "known_hosts"
                if known.read_text() != original:
                    raise PreparationError("SSH записът е редактиран. Отвори отново поддръжката.")
                updated = re.sub(r"(?m)^" + re.escape(saved) + r"(?=\s)", ssh[-1].split("@", 1)[1], original, count=1)
                _write(known, updated)
            difference = ""
            if Path(old).exists():
                command = ["nix", "store", "diff-closures", old, str(system)]
                if screen:
                    difference = plain_output(execute(command, capture_output=True, text=True).stdout)
                else:
                    execute(command)
        # The agent belongs to the deployment. Losing it is never a side effect,
        # and the active system may be unknown to this computer.
        if has_agent and not (Path(system) / "etc/nixagent/source.json").exists():
            question = "Новата система е без nixagent и машината ще изчезне от управлението. Премахни агента?"
            if q:
                q.details = question
                if q.confirm(question, default=False).ask() is not True:
                    return None
            elif input(question + " За потвърждение въведи премахни: ").strip() != "премахни":
                print("Отказано. Готовият build е запазен.")
                return None
        report = f"Цел: {actual} ({ssh[-1]})\nАктивна: {old}\nГотова: {system}"
        if q:
            q.section = "Прилагане на машината"
            q.details = report + ("\n\n" + difference if difference else "")
            answer = q.text(f"За прилагане въведи {actual}:").ask()
            if answer is None or answer.strip() != actual:
                return None
            password = q.password("Sudo парола за admin:",
                                  validate=lambda value: bool(value) and all(c.isprintable() for c in value)
                                  or "Въведи паролата без контролни символи.").ask()
            if password is None:
                return None
        else:
            print("Текуща система: " + old)
            if input("За прилагане въведи hostname " + actual + ": ").strip() != actual:
                print("Отказано. Готовият build е запазен.")
                return None
            password = getpass.getpass("Sudo парола за admin (не се записва): ")

        def sudo(command, screen=None):
            if screen:
                return screen.run(ssh + ["sudo -k -S -p '' -- " + command],
                                  input=password + "\n", capture_output=True, text=True)
            return remote(ssh, "sudo -k -S -p '' -- " + command, input=password + "\n", text=True)

        quote = shlex.quote
        try:
            with q.operation("Прилагане на " + actual) if q else nullcontext() as screen:
                if screen:
                    screen.status("Проверка на sudo…")
                sudo("true", screen)
                if screen:
                    receipt = transfer(system, ssh, password, screen)
                    screen.status("Активация на новата генерация…\n" + receipt)
                else:
                    transfer(system, ssh, password)
                    print("Предишна система за възстановяване: " + old, flush=True)
                # nixagent holds the same lock while it tries a system.
                command = ('set -eu; test "$(readlink -f /run/current-system)" = ' + quote(old) + '; '
                           'nix-store -qR ' + quote(str(system)) + ' >/dev/null; '
                           'nix-env --profile /nix/var/nix/profiles/system --set ' + quote(str(system)) + '; '
                           + quote(str(system) + "/bin/switch-to-configuration") + " switch")
                # --close keeps the lock away from processes that the switch leaves running.
                locked = f"flock -n -E {AGENT_BUSY} --close /run/nixagent-activation.lock sh -c " + quote(command)
                try:
                    sudo(locked, screen)
                    if screen:
                        screen.status("Проверка на активната генерация…\n" + receipt)
                    if inspect("readlink -f /run/current-system", screen) != str(system):
                        raise PreparationError("Активната генерация не съвпада с очакваната.")
                except (OSError, subprocess.SubprocessError, PreparationError, KeyboardInterrupt) as error:
                    if getattr(error, "returncode", None) == AGENT_BUSY:
                        raise PreparationError("nixagent прилага обновяване в момента. Нищо не е променено. "
                                               "Опитай отново след няколко минути.") from None
                    raise PreparationError(f"Активацията може да е частична. Провери активната система.\n"
                                           f"При нужда избери предишната генерация от boot менюто: {old}\n"
                                           f"{error}") from None
            waiting = ""
            try:
                # The unit exits after approval and is skipped on a registered machine.
                with q.operation("Проверка на връзката с управлението") if q else nullcontext() as screen:
                    state = inspect("systemctl is-active nixagent-join.service || true", screen)
                if state in ("active", "activating"):
                    waiting = ("\nМашината чака одобрение в управлението. Кодът за сверка е в journalctl -u nixagent-join. "
                               "Сравни го с nixagentctl pending и изпълни nixagentctl approve КОД --name ИМЕ.")
            except (KeyboardInterrupt, OSError, subprocess.SubprocessError, PreparationError):
                pass  # The activation has already succeeded.
            result = f"Обновено успешно: {actual}\nАктивна: {system}\nПредишна: {old}{waiting}"
            if q:
                result = receipt + "\n" + result
                q.section = "Обновено успешно"
                q.details = result
                if q.confirm(f"Да рестартирам ли {actual}?", default=False).ask() is True:
                    try:
                        with q.operation("Заявка за рестарт") as screen:
                            command = ('test "$(readlink -f /run/current-system)" = ' + quote(str(system))
                                       + ' && test "$(readlink -f /nix/var/nix/profiles/system)" = '
                                       + quote(str(system)) + ' && systemctl reboot --no-block')
                            sudo("sh -c " + quote(command), screen)
                        result += "\nЗаявката за рестарт е приета."
                    except (KeyboardInterrupt, OSError, subprocess.SubprocessError):
                        result += "\nНе е потвърдено приемането на заявката за рестарт. Провери машината."
                return result
            print("Обновено успешно. При нов kernel рестартирайте в удобен момент." + waiting)
            return result
        finally:
            del password


def main():
    p=argparse.ArgumentParser(description='Maintain an installed Nix2office machine: optional menus, local build, explicit remote activation. No partitioning or reinstall.')
    p.add_argument('--deployment',type=Path,default=Path('.deployment'))
    interface = p.add_mutually_exclusive_group()
    interface.add_argument('--edit',action='store_true',help='Open maintenance dashboard with an explicit review before build')
    interface.add_argument('--no-edit',action='store_true',help='Build directly, bypassing the interactive dashboard')
    p.add_argument('--revision',help='Public Nix2office Git revision (40 hex); with --edit defaults to deployment pin, otherwise to helper revision')
    p.add_argument('--apply',action='store_true',help='After build, verify installed target and ask before activation')
    p.add_argument('--target',help='admin@HOST; needed with --apply')
    p.add_argument('--socket',type=Path,help='Reuse an existing authenticated SSH master')
    p.add_argument('--identity',type=Path,help='SSH identity/public selector')
    p.add_argument('--ssh-agent',type=Path,help='SSH agent socket, e.g. GPG agent for YubiKey')
    a=p.parse_args()
    if a.target and not TARGET.fullmatch(a.target):
        p.error("--target expects admin@HOST")
    if a.revision and not re.fullmatch("[0-9a-f]{40}", a.revision):
        p.error("--revision must have 40 lowercase hexadecimal digits")
    q = None
    session = ExitStack()
    try:
        d = a.deployment.expanduser().absolute()
        interactive = a.edit or (not (a.no_edit or a.revision) and os.isatty(0) and os.isatty(1))
        if a.apply and not (interactive or a.target):
            p.error("--apply requires --target admin@HOST outside the dashboard")
        if interactive:
            import questionary

            session.enter_context(dashboard_session())
            q = TerminalMenus(questionary, "Поддръжка")
            machine = edit(d, a.revision)
        else:
            machine = load_machine(d/'machine.toml')
            source = pinned_source(Path.cwd(), 'github:cheirekov/nix2office/'+a.revision if a.revision else os.environ.get('NIX2OFFICE_SOURCE'))
            flake_path = d / "flake.nix"
            nixpkgs = system_pin(flake_path.read_text(encoding="utf-8")) if flake_path.is_file() else None
            catalog = SoftwareCatalog(source, nixpkgs)
            packages = machine['apps']['packages']
            if machine['role'] != 'thin':
                show_package_changes(catalog, d/'flake.lock', packages, packages)
                if note := missing_builds(catalog, packages)[1]:
                    print(note)
            prepare(machine, d, source, update=True, catalog=catalog, nixpkgs=nixpkgs)
            summary(machine)
        result = d / "result-maintenance"
        with q.operation("Локален build") if q else nullcontext() as screen:
            execute = screen.run if screen else run
            execute(["nix", "build", "--option", "builders", "", "--out-link", str(result),
                     f'{d}#nixosConfigurations.{machine["hostname"]}.config.system.build.toplevel'])
            system = result.resolve(strict=True)
            if not SYSTEM_PATH.fullmatch(str(system)):
                raise PreparationError("Неочакван път на готовата генерация.")
        if q:
            q.section = "Готов локален build"
            built = f"Готова генерация: {system}"
            q.details = built + "\n\n" + q.details
            apply_label = f'Приложи на {machine["hostname"]}'
            action = q.select("Следващо действие:", choices=["Завърши с локалния build", apply_label],
                              default=apply_label if a.apply else "Завърши с локалния build").ask()
            if action == apply_label:
                result_text = apply_system(system, d, machine, a, q)
                q.result("Резултат от поддръжката", result_text or built + "\nПрилагането е отменено.")
        else:
            print("Готов build: " + str(system))
            if a.apply:
                apply_system(system, d, machine, a)
            else:
                print("Системата на офис машината не е променена. За прилагане: --apply --target admin@HOST.")
        return 0
    except (KeyboardInterrupt, EOFError):
        if q:
            if q.details:
                q.result("Прекъснато", q.details)
        else:
            print("Отказано.")
        return 130
    except (ConfigError, PreparationError, OSError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, (ConfigError, PreparationError)) else type(error).__name__
        if q:
            q.result("Поддръжката спря", message + "\n\n" + q.details)
        else:
            print("Поддръжката спря: " + message)
        return 1
    finally:
        session.close()
