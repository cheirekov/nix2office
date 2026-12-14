"""Build and explicitly apply an existing private deployment. Never invokes disko."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import getpass
from io import StringIO
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tomllib

from .config import ConfigError, load_machine, validate_machine
from .deployment import (
    PreparationError, _write, check_destination, pinned_source, prepare,
    prepare_rdp_secret, prepare_rustdesk_secret, summary,
)
from .editors import edit_applications, edit_desktop, edit_files, edit_hardware
from .remote_support import choose as choose_remote_support
from .revisions import Revision, UpdateCheck, checked_update, pick_explicit_revision, revision_report
from .software import SoftwareCatalog, choose_software, package_delta, show_package_changes, supports_packages
from .thin_client import edit_connections
from .tui import Section, TerminalMenus, choose_section


SOURCE_LINE = re.compile(r'^([ \t]*inputs\.nix2office\.url\s*=\s*)("(?:[^"\\\n]|\\.)*")(\s*;)', re.M)
EDITABLE = {
    "apps": ("browser", "office", "artcraft", "pdf_editor", "nextcloud", "extra", "packages"),
    "fonts": ("office_fallbacks", "microsoft_core"),
    "remote_support": ("mode", "id_server", "relay_server", "public_key", "ip_whitelist", "direct_ip_access"),
    "tools": ("comma",),
    "keyboard": ("bulgarian",),
    "devices": ("bluetooth", "unfree_firmware"),
    "performance": ("cpu_governor",),
    "sharing": ("mode", "workgroup", "folder", "network", "read_only"),
    "vpn": ("wireguard", "tailscale", "zerotier", "zerotier_networks"),
    "thin_client": ("profiles", "portals", "credentials", "redirect", "kep_provider", "usb_storage",
                    "allow_other_account", "allow_personal_connections", "fullscreen",
                    "unicode_keyboard", "gfx", "startup", "startup_profile",
                    "native_clients", "aws_workspaces"),
}


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def remote(ssh, command, **kwargs):
    return run(ssh + [command], **kwargs)


def transfer(system, ssh, password):
    paths = subprocess.check_output(['nix-store', '-qR', str(system)], text=True).splitlines()
    missing = []
    for start in range(0, len(paths), 128):
        missing += remote(ssh, 'nix-store --check-validity --print-invalid ' + shlex.join(paths[start:start+128]),
                          capture_output=True, text=True).stdout.splitlines()
    if not missing:
        print('Цялата closure вече е на машината.')
        return
    print(f'Прехвърляне на {len(missing)} липсващи store paths (gzip).', flush=True)
    exporter = subprocess.Popen(['nix-store', '--export', *missing], stdout=subprocess.PIPE)
    compressor = subprocess.Popen(['gzip', '-1'], stdin=exporter.stdout, stdout=subprocess.PIPE)
    exporter.stdout.close()
    # The password is one hidden input line; it is never an argument, file or log.
    command = "sudo -k -S -p '' -- sh -c " + shlex.quote('set -eu; gzip -d | nix-store --import')
    importer = subprocess.Popen(ssh + [command], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        importer.stdin.write((password+'\n').encode()); importer.stdin.flush()
        shutil.copyfileobj(compressor.stdout, importer.stdin)
        importer.stdin.close()
        statuses = [importer.wait(), compressor.wait(), exporter.wait()]
        if any(statuses):
            raise PreparationError('Closure transfer failed; activation has not started.')
    finally:
        compressor.stdout.close()
        for p in (importer, compressor, exporter):
            if p.poll() is None:
                p.terminate(); p.wait()


def toml_value(value):
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key} = {toml_value(item)}" for key, item in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(toml_value, value)) + "]"
    return json.dumps(value, ensure_ascii=False).replace("\x7f", r"\u007f")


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
        table = raw.setdefault(section, {})
        table.update(fields)
        if section == "apps" and fields.get("packages") == []:
            # An absent empty setting also works with pre-catalog adapters.
            del table["packages"]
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


def review(before, after, source, selected_source, catalog, lock_path, new_rustdesk_secret, new_rdp_secret=False):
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
    if new_rustdesk_secret:
        print("  rustdesk.yaml: създаване на криптирана RustDesk парола")
    if new_rdp_secret:
        print("  rdp.yaml: създаване на криптирана RDP парола")
    if not changes and selected_source == source:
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
        return pinned_source(Path.cwd(), os.environ.get("NIX2OFFICE_SOURCE"))

    machine_path = deployment / "machine.toml"
    flake_path = deployment / "flake.nix"
    original_machine = machine_path.read_text(encoding="utf-8")
    try:
        before = validate_machine(tomllib.loads(original_machine))
    except tomllib.TOMLDecodeError:
        raise ConfigError("Cannot read machine.toml (TOMLDecodeError); check its syntax.") from None
    machine = deepcopy(before)
    original_flake = flake_path.read_text(encoding="utf-8")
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
              if requested_source else checked_update(source))
    capabilities = {}
    default = "overview"
    status = update.message

    while True:
        pin_label = "Текуща ревизия на deployment-а"
        if selected_source != source:
            pin_label = ("Последна проверена ревизия" if selected_source == update.source
                         else "Избрана ревизия")
        offers = []
        if update.source and selected_source != update.source:
            offers.append(Section("update_only", "Обнови системата и пакетите",
                                  "Избери проверената ревизия и прегледай версиите.\n" + update.message))
            if machine["role"] != "thin":
                offers.append(Section("update_apps", "Обнови и редактирай програми",
                                      "Отвори каталога на проверената ревизия.\n" + update.message))
        selected_apps = machine["apps"]["extra"] + machine["apps"]["packages"]
        entries = [
            Section("overview", "Обобщение", f'{machine["hostname"]} · {machine["role"]} · {pin_label}'),
            *offers,
            Section("desktop", "Работна среда", f'US + BG · {machine["keyboard"]["bulgarian"]}'),
            Section("programs", "Приложения", f'{machine["apps"]["browser"]} · {machine["apps"]["office"]}'
                    + (f'\nДопълнителни · {", ".join(selected_apps)}' if selected_apps else "")),
            Section("files", "Файлове и мрежа" if machine["role"] != "thin" else "Мрежа",
                    "Синхронизация, споделяне и VPN" if machine["role"] != "thin" else "VPN"),
            *([Section("connections", "Отдалечени връзки",
                       f'RDP профили · {len(machine["thin_client"]["profiles"])}')]
              if machine["role"] != "office" else []),
            Section("rustdesk", "Отдалечена поддръжка", f'RustDesk · {machine["remote_support"]["mode"]}'),
            Section("hardware", "Хардуер и оптимизации", "Записани хардуерни данни, firmware и CPU режим."),
            *([Section("comma", "Временни приложения",
                       "Comma · включено" if machine["tools"]["comma"] else "Comma · изключено")]
              if machine["role"] != "thin" else []),
            Section("update", "Обновяване", f"{pin_label}\n{update.message}"),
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
        candidate = selected_source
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
                catalog = SoftwareCatalog(candidate) if capabilities[candidate] else None
                choose_software(draft, q, catalog)
            finally:
                q.details = ""

        try:
            if section == "overview":
                q.details = revision_report(Revision(candidate), draft)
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
            elif section == "rustdesk":
                choose_remote_support(draft, q, ask)
            elif section == "comma":
                draft["tools"]["comma"] = ask(q.confirm("Comma с готов малък индекс?", default=draft["tools"]["comma"]))
            elif section == "update":
                target = requested_source or update.source or helper_source()
                preview = target if candidate == source else candidate
                q.details = revision_report(Revision(preview), draft, previous=Revision(source), before=before)
                if requested_source:
                    status = f"Избран е pin от --revision · {target}"
                else:
                    choices = [
                        q.Choice(f"Запази deployment pin · {source}", value=source),
                    ]
                    if target != source:
                        label = "Проверена ревизия от main" if update.source else "Ревизия на стартирания помощник"
                        choices.append(q.Choice(f"{label} · {target}", value=target))
                    if candidate not in (source, target):
                        choices.append(q.Choice(f"Запази избраната ревизия · {candidate}", value=candidate))
                    choices.append(q.Choice("Въведи точна Git ревизия", value="custom"))
                    selection = ask(q.select("Ревизия за следващия build:", choices=choices, default=candidate))
                    if selection == "custom":
                        q.details = ""
                        if explicit := pick_explicit_revision(q):
                            candidate = explicit
                    else:
                        candidate = selection
            elif section == "review":
                if machine["role"] != "thin" and machine["apps"]["packages"]:
                    if candidate not in capabilities:
                        capabilities[candidate] = supports_packages(candidate)
                    if not capabilities[candidate]:
                        raise ConfigError("Избери ревизия с поддръжка на apps.packages от „Обновяване“.")
                new_secret = (before["remote_support"]["mode"] != "unattended"
                              and machine["remote_support"]["mode"] == "unattended"
                              and not (deployment / "rustdesk.yaml").exists())
                uses_rdp_secret = machine["role"] != "office" and machine["thin_client"]["credentials"] == "sops"
                rdp_secret_exists = (deployment / "rdp.yaml").is_file()
                new_rdp_secret = uses_rdp_secret and not rdp_secret_exists
                if (uses_rdp_secret and (new_rdp_secret or before["thin_client"]["credentials"] != "sops")
                        and 'sops.secrets.rdp-password' not in original_flake):
                    raise ConfigError("Този deployment flake няма RDP интеграция със SOPS. Запази интерактивен вход.")
                report = StringIO()
                with redirect_stdout(report):
                    changes = review(before, machine, source, candidate, SoftwareCatalog(candidate),
                                     deployment / "flake.lock", new_secret, new_rdp_secret)
                new_destinations = reused_rdp_destinations(before, machine, rdp_secret_exists)
                if new_destinations:
                    report.write("\nНови получатели на съществуващата RDP парола:\n")
                    for host, port, user in new_destinations:
                        report.write(f"  {user} @ {host}:{port}\n")
                q.details = report.getvalue() + "\n" + revision_report(
                    Revision(candidate), machine, previous=Revision(source), before=before,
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
        except KeyboardInterrupt:
            status = "Отказано. Избери раздел."
        except (ConfigError, PreparationError) as error:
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
        prepare_rustdesk_secret(machine, deployment)
    if new_rdp_secret:
        prepare_rdp_secret(machine, deployment)
    if updated_machine != original_machine:
        _write(machine_path, updated_machine)
    if selected_source != source:
        start, end = source_line.span(2)
        _write(flake_path, original_flake[:start] + json.dumps(selected_source) + original_flake[end:])
    print(f"Ревизия за build: {selected_source}")
    return machine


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
    if a.apply and (not a.target or not re.fullmatch(r'admin@[A-Za-z0-9][A-Za-z0-9.-]*',a.target)):
        p.error('--apply requires --target admin@HOST')
    if a.revision and not re.fullmatch('[0-9a-f]{40}',a.revision):
        p.error('--revision must have 40 lowercase hexadecimal digits')
    try:
        d=a.deployment.expanduser().absolute()
        interactive = a.edit or (
            not (a.no_edit or a.revision) and os.isatty(0) and os.isatty(1)
        )
        if interactive:
            machine = edit(d, a.revision)
        else:
            machine = load_machine(d/'machine.toml')
            source = pinned_source(Path.cwd(), 'github:cheirekov/nix2office/'+a.revision if a.revision else os.environ.get('NIX2OFFICE_SOURCE'))
            catalog = SoftwareCatalog(source)
            packages = machine['apps']['packages']
            if machine['role'] != 'thin':
                show_package_changes(catalog, d/'flake.lock', packages, packages)
            prepare(machine, d, source, update=True, catalog=catalog)
            summary(machine)
        result=d/'result-maintenance'
        run(['nix','build','--option','builders','','--out-link',str(result),
             f'{d}#nixosConfigurations.{machine["hostname"]}.config.system.build.toplevel'])
        system=result.resolve(strict=True)
        if not re.fullmatch(r'/nix/store/[a-z0-9]{32}-nixos-system-[A-Za-z0-9.+_-]+',str(system)):
            raise PreparationError('Unexpected system output path.')
        print('Готов build: '+str(system))
        if not a.apply:
            print('Системата на офис машината не е променена. За прилагане: --apply --target admin@HOST.')
            return 0
        known=d/'known_hosts'
        if not known.is_file():
            raise PreparationError('Missing deployment known_hosts; verify the installed SSH host key first.')
        ssh=['ssh','-F','/dev/null','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(known),
             '-o','BatchMode=yes','-o','ConnectTimeout=10']
        if a.socket: ssh += ['-S',str(a.socket.expanduser().resolve())]
        if a.identity: ssh += ['-o','IdentitiesOnly=yes','-i',str(a.identity.expanduser().resolve())]
        if a.ssh_agent: ssh += ['-o','IdentityAgent='+str(a.ssh_agent.expanduser().resolve())]
        ssh += [a.target]
        actual=remote(ssh,'test -e /etc/NIXOS && test ! -e /iso && hostname',capture_output=True,text=True).stdout.strip()
        if actual != machine['hostname']:
            raise PreparationError('Target hostname/live-environment check failed; no transfer or activation.')
        old=remote(ssh,'readlink -f /run/current-system',capture_output=True,text=True).stdout.strip()
        if not re.fullmatch(r'/nix/store/[a-z0-9]{32}-nixos-system-[A-Za-z0-9.+_-]+',old):
            raise PreparationError('Invalid current system path.')
        print('Текуща система: '+old)
        if Path(old).exists():
            run(['nix','store','diff-closures',old,str(system)])
        if not os.isatty(0) or not os.isatty(2):
            raise PreparationError('Activation requires an interactive terminal for confirmation and password.')
        if input('За прилагане въведи hostname '+actual+': ').strip() != actual:
            print('Отказано; готовият build е запазен.')
            return 0
        password=getpass.getpass('Sudo парола за admin (не се записва): ')
        # Verify before any binary stream; a wrong password cannot consume NAR data.
        remote(ssh,"sudo -k -S -p '' -- true",input=password+'\n',text=True)
        try:
            transfer(system,ssh,password)
            q=shlex.quote
            command='set -eu; test "$(readlink -f /run/current-system)" = '+q(old)+'; '
            command+='nix-store -qR '+q(str(system))+' >/dev/null; '
            command+='nix-env --profile /nix/var/nix/profiles/system --set '+q(str(system))+'; '
            command+=q(str(system)+'/bin/switch-to-configuration')+' switch'
            print('Предишна система за възстановяване: '+old,flush=True)
            remote(ssh,"sudo -k -S -p '' -- sh -c "+q(command),input=password+'\n',text=True)
        finally:
            del password
        active=remote(ssh,'readlink -f /run/current-system',capture_output=True,text=True).stdout.strip()
        if active != str(system):
            raise PreparationError('Activation did not leave the expected active system; inspect before retrying.')
        print('Обновено успешно. При нов kernel рестартирайте в удобен момент.')
        return 0
    except (KeyboardInterrupt,EOFError):
        print('Отказано.');return 130
    except (ConfigError,PreparationError,OSError,subprocess.CalledProcessError) as e:
        print('Поддръжката спря: '+(str(e) if isinstance(e,(ConfigError,PreparationError)) else type(e).__name__))
        print('Не използвайте #install за поправка на обновяване. При частична activation изберете предишна генерация от boot менюто.')
        return 1
