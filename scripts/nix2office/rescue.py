"""Interactive rescue-to-install orchestration. Erasure requires a final typed disk ID."""
from contextlib import contextmanager, suppress
import ipaddress
import json
import os
import shlex
from pathlib import Path
import socket as sockets
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

from .draft import directory, load, save
from .config import ConfigError, load_machine
from .deployment import PreparationError, check_destination, pinned_source, prepare
from .hardware import probe
from .maintenance import write_standard_extras
from .revisions import Revision, checked_update, source_sha
from .system_updates import check_system_update
from .tui import INSTALL_PROGRESS_PREFIX, TerminalMenus, plain_output
from .wizard import Cancelled, wizard

ASKPASS = """#!{python} -I
import socket, sys
with socket.socket(socket.AF_UNIX) as client:
    client.connect({path!r})
    while chunk := client.recv(4096):
        sys.stdout.buffer.write(chunk)
"""


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


@contextmanager
def askpass(private, password):
    """Give OpenSSH the password over a private socket, never argv, a file or the environment."""
    path = private / "askpass.sock"
    helper = private / "askpass"
    helper.write_text(ASKPASS.format(python=sys.executable, path=str(path)))
    helper.chmod(0o700)
    with sockets.socket(sockets.AF_UNIX) as server:
        server.bind(str(path))
        server.listen()

        def serve():
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection, suppress(OSError):
                    connection.sendall((password + "\n").encode())

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield {**os.environ, "SSH_ASKPASS": str(helper), "SSH_ASKPASS_REQUIRE": "force"}
        finally:
            server.shutdown(sockets.SHUT_RDWR)
            thread.join(timeout=1)
            path.unlink(missing_ok=True)


def log_in(q, base, private):
    """Ask in our own masked field, then open the shared SSH connection."""
    log = private / "ssh-login.log"
    q.section = ""
    q.details = "Паролата на nixos е показана на екрана на nixos-rescue."
    for _ in range(3):
        password = q.password("Парола на nixos в rescue:",
                              validate=lambda value: bool(value) or "Въведи паролата.").ask()
        if password is None:
            raise Cancelled
        with q.operation("Вход в rescue"), askpass(private, password) as environment, log.open("w") as errors:
            result = subprocess.run(base + ["-o", "NumberOfPasswordPrompts=1", "-fN", "rescue"],
                                    env=environment, stdin=subprocess.DEVNULL, stderr=errors)
        q.details = ""
        if result.returncode == 0:
            return
        reason = plain_output(log.read_text(errors="replace")).strip()
        # A helper which cannot start also ends in "Permission denied".
        if "Permission denied" not in reason or "ssh_askpass" in reason:
            raise PreparationError("SSH връзката с rescue не се осъществи: " + reason[-500:])
        q.details = "Паролата не е приета. Провери я на екрана на nixos-rescue и опитай отново."
    raise PreparationError("Rescue отхвърли паролата три пъти.")


def check_rescue(ssh):
    # Passwordless root in the temporary rescue is required by install-built.py.
    # An installed workstation must never be treated as rescue just by its name.
    run(ssh + ["test -e /iso && findmnt -n -t squashfs,iso9660 >/dev/null && "
               "test -e /etc/NIXOS && test \"$(id -un)\" = nixos && sudo -n true"])


def recovery_command(host, dest, resume=False):
    return shlex.join(['nix', 'run', '--refresh', '--option', 'builders', '',
                       'github:cheirekov/nix2office#install', '--', '--target', host,
                       '--output', str(dest), '--resume' if resume else '--prepared'])


def install(args):
    import questionary

    q = TerminalMenus(questionary, "Първа инсталация")
    def ask(question):
        value = question.ask()
        if value is None:
            raise Cancelled
        return value

    if args.config or args.update or args.check or args.probe or args.recommend or args.hardware_json or args.ssh_socket or args.ssh_config:
        raise ConfigError("--rescue accepts --target IP, --output DIR and optional --prepared/--resume; use #configure for advanced modes.")
    if args.resume and args.prepared:
        raise ConfigError("Choose --prepared (fresh install) or --resume (already mounted disk), not both.")
    source = None
    nixpkgs = None
    revision_options = None
    if not (args.resume or args.prepared):
        source = pinned_source(args.project, args.source)
        with q.operation("Проверка за по-нова системна ревизия"):
            revision_options = checked_update(source)
        q.details = revision_options.message if not revision_options.newer else ""
        if revision_options.newer:
            q.section = "Система"
            q.details = "Следва отделен избор на системния nixpkgs."
            short_source = (source_sha(source) or source.rsplit("/", 1)[-1])[:12]
            choices = [q.Choice(f"Запази текущия Nix2office · {short_source}", value=source)]
            choices.extend(q.Choice(f"Проверен Nix2office · {option.source.rsplit('/', 1)[-1][:12]}", value=option.source)
                           for option in revision_options.newer)
            source = ask(q.select("Има по-нова проверена ревизия на Nix2office.",
                                  choices=choices, default=source))
            q.details = ""
            q.section = ""
        with q.operation("Проверка на системния nixpkgs"):
            try:
                current, latest, message = check_system_update(Revision(source))
            except (ConfigError, OSError, KeyError, TypeError, ValueError):
                current = latest = None
                message = "Проверката на NixOS канала е недостъпна."
        q.details = message
        if latest:
            nixpkgs = ask(q.select("Избери nixpkgs за инсталацията", choices=[
                q.Choice(f"По-нова ревизия · {latest.label}", value=latest.ref),
                q.Choice(f"Запази текущата · {current.label}", value="current"),
            ], default=latest.ref))
            if nixpkgs == "current":
                nixpkgs = None
            q.details = ""
    last = directory(Path(args.output).expanduser().absolute().parent) / 'last-rescue.json'
    def valid_host(value):
        try:
            ipaddress.IPv4Address(value)
            return True
        except ValueError:
            return 'Въведи IPv4 адреса от rescue екрана, например 192.168.1.50.'
    host = args.target or ask(q.text("IP адресът от екрана на nixos-rescue:", default=load(last).get('host', ''), validate=valid_host))
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        raise ConfigError("Enter the rescue IPv4 address only, without user@ or SSH options.") from None
    save(last, {'host': host})
    dest = Path(args.output).expanduser().absolute()
    if args.resume or args.prepared:
        check_destination(dest, update=True)
    else:
        if (dest / 'machine.toml').is_file() and (dest / '.nix2office.json').is_file():
            raise PreparationError('Вече има подготвена конфигурация. За нова инсталация от нея:\n'
                                   + recovery_command(host, dest)
                                   + '\nАко инсталацията вече е започнала и дискът е монтиран:\n'
                                   + recovery_command(host, dest, resume=True))
        check_destination(dest)
    with tempfile.TemporaryDirectory(prefix="nix2office-rescue-") as tmp:
        private = Path(tmp)
        # A private known_hosts prevents IP reuse from clobbering normal SSH trust.
        scanned = subprocess.run(["ssh-keyscan", "-T", "5", "-t", "ed25519", host],
                                 capture_output=True, text=True, timeout=15)
        lines = [line for line in scanned.stdout.splitlines() if line.startswith(host + " ")]
        if len(lines) != 1:
            raise PreparationError("Cannot read the rescue ED25519 host key; check IP/network.")
        known = private / "known_hosts"
        known.write_text(lines[0] + "\n")
        known.chmod(0o600)
        fp = subprocess.check_output(["ssh-keygen", "-lf", str(known)], text=True).strip()
        q.details = ("На rescue конзолата: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub\n"
                     "Получен през мрежата ключ: " + fp)
        # Wait for Enter here, so it cannot fall through into the password field.
        if not ask(q.confirm("Отпечатъкът съвпада ли с този на конзолата?", default=False, auto_enter=False)):
            raise Cancelled
        q.details = ""
        socket = private / "ssh.sock"
        config = private / "ssh_config"
        config.write_text(f'''Host rescue
  HostName {host}
  User nixos
  UserKnownHostsFile {known}
  StrictHostKeyChecking yes
  ForwardAgent no
  IdentityAgent none
  IdentityFile none
  IdentitiesOnly yes
  PreferredAuthentications password,keyboard-interactive
  ControlMaster auto
  ControlPersist 30m
  ControlPath {socket}
  ConnectTimeout 10
  ServerAliveInterval 30
''')
        config.chmod(0o600)
        base = ["ssh", "-F", str(config)]
        format_marker = private / "format-started"
        command = None
        try:
            log_in(q, base, private)
            ssh = base + ["-o", "BatchMode=yes", "rescue"]
            check_rescue(ssh)
            if not (args.resume or args.prepared):
                inventory = probe("rescue", config, socket)
                local_args = SimpleNamespace(**vars(args))
                local_args.target, local_args.ssh_config, local_args.ssh_socket = "rescue", config, socket
                local_args.draft_scope = host
                local_args.revision_options = revision_options
                local_args.nixpkgs = nixpkgs
                machine, dest, generated, source = wizard(local_args, source, sectioned=True, inventory=inventory)
                dest = prepare(machine, dest, source, generated, menus=q, nixpkgs=nixpkgs)
                (dest / "hardware.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n")
                (dest / "hardware.json").chmod(0o600)
                run(["git", "-C", str(dest), "add", "--", "hardware.json"])
            machine = load_machine(dest / "machine.toml")
            hostname, disk = machine["hostname"], machine["disk"]
            # A saved deployment may predate the standard extras; the file is valid here.
            extras_note = ""
            if (args.resume or args.prepared) and write_standard_extras(dest):
                extras_note = "В deployment-а са включени стандартните шрифтове, unfree firmware и unfree пакетите."
            # Git flakes include tracked deployment files, never the ignored age keys.
            command = [sys.executable, str(Path(__file__).resolve().parents[1] / "install-built.py"),
                       "--target", f"nixos@{host}", "--socket", str(socket), "--disk", disk,
                       "--deployment", str(dest)]
            if args.resume:
                command += ["--resume"]
            with q.operation("Локален build и проверка на целевия диск") as screen:
                screen.run(["nix", "build", "--option", "builders", "", "--out-link", str(dest / "result"),
                            f"{dest}#nixosConfigurations.{hostname}.config.system.build.toplevel",
                            f"{dest}#nixosConfigurations.{hostname}.config.system.build.diskoScript"])
                screen.status("Проверка на целевия диск…")
                screen.run(command)
            q.details = "\n".join(filter(None, (extras_note, q.details)))
            if not ask(q.confirm("Build и проверките приключиха. Да започна инсталация?", default=False)):
                q.result("Готов локален build", f"Готов build в {dest}.\n\n"
                         + recovery_command(host, dest, resume=args.resume))
                return 0
            action = "Продължаване БЕЗ форматиране" if args.resume else "ИЗТРИВАНЕ НА ЦЕЛИЯ ДИСК"
            q.details = f"{action}: {disk} на {host} → {hostname}"
            if ask(q.text("За потвърждение въведи целия /dev/disk/by-id/... път:")) != disk:
                raise Cancelled
            transfer_receipt = ""
            with q.operation("Инсталиране на " + hostname) as screen:
                def progress(line):
                    nonlocal transfer_receipt
                    if not line.startswith(INSTALL_PROGRESS_PREFIX):
                        return False
                    kind, _, message = line[len(INSTALL_PROGRESS_PREFIX):].partition("\t")
                    if kind == "transfer":
                        transfer_receipt = message
                        screen.status(message)
                    elif kind == "stage":
                        screen.status("\n".join(filter(None, (message, transfer_receipt))))
                    else:
                        return False
                    return True

                screen.run(command + ["--execute", "--format-marker", str(format_marker), "--dashboard-progress"],
                           on_line=progress)
            result = f"Инсталирано: {hostname}\nИзбери вътрешния SSD от boot менюто."
            if transfer_receipt:
                result += "\n" + transfer_receipt
            q.section = "Инсталирано успешно"
            q.details = result
            if q.confirm(f"Да рестартирам ли {hostname}?", default=False).ask() is True:
                try:
                    with q.operation("Заявка за рестарт") as screen:
                        screen.run(ssh + ["sudo -n sync && sudo -n systemctl reboot --no-block"])
                    result += "\nЗаявката за рестарт е приета."
                except (KeyboardInterrupt, OSError, subprocess.SubprocessError):
                    result += "\nНе е потвърдено приемането на заявката за рестарт. Провери машината."
            q.result("Резултат от инсталацията", result)
        except (ConfigError, PreparationError, subprocess.SubprocessError, OSError, KeyboardInterrupt, Cancelled) as error:
            cancelled = isinstance(error, (KeyboardInterrupt, Cancelled))
            result = [q.details]
            if isinstance(error, (ConfigError, PreparationError)):
                result.append(str(error))
            if (dest / 'machine.toml').is_file():
                result.append('Конфигурацията е запазена.')
                resume = args.resume or format_marker.exists()
                if resume:
                    if command is not None and resume_mounts_verified(command, args.resume):
                        result.append('Целевият диск е монтиран. Продължи без форматиране с:')
                    else:
                        result.append('Преди продължаване провери дяловете и монтирай избрания root на /mnt, '
                                      'а при UEFI и EFI дяла на /mnt/boot. След това използвай:')
                else:
                    result.append('Можеш да повториш инсталацията със запазените настройки с:')
                result.append(recovery_command(host, dest, resume))
            else:
                result.append('Отговорите от менютата са в локалната .nix2office чернова.')
            q.result("Отказано" if cancelled else "Инсталацията спря", "\n\n".join(filter(None, result)))
            return 130 if cancelled else 1
        finally:
            subprocess.run(base + ["-O", "exit", "rescue"], capture_output=True)
    return 0


def resume_mounts_verified(command, resume):
    check = command if resume else command + ["--resume"]
    try:
        run(check, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        return False
    return True
