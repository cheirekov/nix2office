"""Create a private Git flake; credentials never become Nix inputs."""
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import string
import subprocess
from urllib.parse import parse_qs, urlparse

from .agent import ENCRYPTED, PROFILE, check_encrypted, check_saved, configured, load_pack, pack_check
from .config import ConfigError, KEP_PROVIDERS, KIOSK_CLIENTS, dump_machine, kiosk_client_names, load_machine, validate_machine
from .wireguard import imported_env, matching_env, profile_digest, secret_matches


class PreparationError(RuntimeError):
    pass


def run(*args, **kwargs):
    # Always capture subprocess output: a failing secret-handling tool may echo input.
    try:
        return subprocess.run(args, check=True, text=True, capture_output=True, **kwargs)
    except (OSError, subprocess.CalledProcessError):
        raise PreparationError(f"{Path(args[0]).name} failed; secret-handling output was not displayed.") from None


def pinned_source(project, override=None):
    if override:
        source = override
    elif (project / "modules/office.nix").is_file() and (project / ".git").exists():
        status = run("git", "-C", str(project), "status", "--porcelain", "--untracked-files=normal").stdout
        if status.strip():
            raise PreparationError("Commit the public project before preparing a deployment; its source must be pinned to a clean revision.")
        revision = run("git", "-C", str(project), "rev-parse", "HEAD").stdout.strip()
        source = f"git+{project.resolve().as_uri()}?rev={revision}"
    else:
        source = os.environ.get("NIX2OFFICE_SOURCE", "")
    immutable = re.fullmatch(r"github:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[0-9a-f]{40}", source or "")
    if not immutable and source and source.startswith(("git+file:", "git+https:", "git+ssh:")):
        rev = parse_qs(urlparse(source).query).get("rev", [""])
        immutable = len(rev) == 1 and re.fullmatch(r"[0-9a-f]{40}", rev[0])
    if not immutable or any(c in source for c in ("\n", "\r", "${")):
        raise PreparationError("Use a clean Nix2office checkout, or --source with an immutable Git revision (40 hexadecimal digits).")
    return source


def check_destination(dest, update=False):
    """Refuse overwrites and public output paths before collecting passwords."""
    dest = Path(os.path.abspath(dest.expanduser()))
    if dest.is_symlink():
        raise PreparationError("The deployment directory must not be a symlink.")
    if dest.exists() and not update:
        raise PreparationError("Deployment directory already exists. Keep its keys intact; choose another --output (for example .deployment/new-office).")
    if update and (not (dest / "machine.toml").is_file() or not (dest / ".nix2office.json").is_file()):
        raise PreparationError("--update requires a deployment created by this assistant; legacy deployments need explicit migration.")
    parent = dest.parent
    while not parent.exists():
        parent = parent.parent
    result = subprocess.run(["git", "-C", str(parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if result.returncode == 0:
        gitroot = Path(result.stdout.strip()).resolve()
        # An existing deployment is its own repository, whose ignore rules protect keys.
        candidate = dest / "keys/host.age"
        ignored = subprocess.run(["git", "-C", str(gitroot), "check-ignore", "-q", "--", str(candidate)], capture_output=True)
        if ignored.returncode != 0:
            raise PreparationError("The output is inside a Git checkout without private-deployment ignore rules. Use an ignored .deployment directory or a location outside that checkout.")
    return dest


def _write(path, content):
    path = Path(path)
    if path.is_symlink():
        raise PreparationError("Refusing to replace a symlink inside the deployment.")
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def prompt_password(label, minimum=8, maximum=None, *, menus=None):
    # No piped-input fallback: getpass would otherwise warn and echo on stdin.
    if not os.isatty(0) or not os.isatty(2):
        raise PreparationError("Passwords require an interactive terminal. Use --generate-passwords for an unattended preparation.")

    def ask(message):
        if menus is None:
            return getpass.getpass(message)
        value = menus.password(message).ask()
        if value is None:
            raise KeyboardInterrupt
        return value

    notice = print if menus is None else menus.notice
    if menus:
        menus.section = "Пароли"
        menus.details = ""
    while True:
        visibility = "не се показва" if menus is None else "показват се звездички"
        first = ask(f"Парола за {label} ({visibility}): ")
        if len(first) < minimum or (maximum is not None and len(first) > maximum) or any(ord(c) < 32 or ord(c) == 127 for c in first):
            limits = f"{minimum}–{maximum}" if maximum is not None else f"поне {minimum}"
            notice(f"Използвай {limits} знака, без контролни символи. Опитай отново.")
            continue
        second = ask("Повтори паролата: ")
        if first != second:
            notice("Паролите не съвпадат. Опитай отново.")
        else:
            return first


def collect_passwords(user, generate=False, *, menus=None):
    if generate:
        alphabet = string.ascii_letters + string.digits
        return {name: "".join(secrets.choice(alphabet) for _ in range(20)) for name in (user, "admin")}
    return {name: prompt_password(name, menus=menus) for name in (user, "admin")}


# Set in the private flake, so it also covers pins whose module allows only listed packages.
UNFREE_MODULE = "{ nixpkgs.config.allowUnfree = true; }"
UNFREE_SETTING = re.compile(r"^[^#\n]*\bnixpkgs\.config\.allowUnfree\s*=\s*(true|false)\b", re.M)
OFFICE_MODULE = re.compile(r"^([ \t]*)nix2office\.nixosModules\.office[ \t]*\n", re.M)


def allow_unfree(flake_text):
    """Return the flake with unfree packages allowed, or None if it must be edited by hand."""
    if setting := UNFREE_SETTING.search(flake_text):
        return flake_text if setting[1] == "true" else None
    if len(OFFICE_MODULE.findall(flake_text)) != 1:
        return None
    return OFFICE_MODULE.sub(lambda match: f"{match[0]}{match[1]}{UNFREE_MODULE}\n", flake_text)


def _flake(source, nixpkgs=None):
    source_nix = json.dumps(source)
    content = '''{
  description = "Private Nix2office deployment";
  inputs.nix2office.url = SOURCE;
  inputs.nixpkgs.follows = "nix2office/nixpkgs";
  outputs = { nix2office, nixpkgs, ... }:
    let machine = builtins.fromTOML (builtins.readFile ./machine.toml);
    in {
      nixosConfigurations.${machine.hostname} = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [
          nix2office.nixosModules.office
          UNFREE
          nix2office.nixosModules.disk
          (nix2office.lib.machineModule ./machine.toml)
          ./host.nix
          ({ config, lib, ... }: lib.mkIf ((machine.remote_support.mode or "off") == "unattended") {
            sops.secrets.rustdesk-password = {
              sopsFile = ./rustdesk.yaml;
              key = "password";
              owner = machine.user.name;
              mode = "0400";
            };
            nix2office.remoteSupport.passwordFile = config.sops.secrets.rustdesk-password.path;
          })
          ({ config, lib, ... }: lib.mkIf ((machine.role or "office") != "office" && (machine.thin_client.credentials or "interactive") == "sops") {
            sops.secrets.rdp-password = {
              sopsFile = ./rdp.yaml;
              key = "password";
              owner = machine.user.name;
              mode = "0400";
            };
            nix2office.thinClient.passwordFile = config.sops.secrets.rdp-password.path;
          })
        ];
      };
    };
}
'''.replace("SOURCE", source_nix).replace("UNFREE", UNFREE_MODULE)
    if nixpkgs:
        from .system_updates import pin_system
        content = pin_system(content, nixpkgs)
    return content


def _host(user):
    return '''{ config, ... }: {
  assertions = [ {
    assertion = config.nix2office.user.name == INITIAL_USER;
    message = "Changing the installed login name needs a separate home/ownership/keyring migration or a new deployment.";
  } ];
  nix2office = {
    officePasswordFile = config.sops.secrets.office.path;
    adminPasswordFile = config.sops.secrets.admin.path;
  };
  sops = {
    defaultSopsFile = ./secrets.yaml;
    age.keyFile = "/var/lib/sops-nix/key.txt";
    age.sshKeyPaths = [];
    gnupg.sshKeyPaths = [];
    secrets.office.neededForUsers = true;
    secrets.admin.neededForUsers = true;
  };
}
'''.replace("INITIAL_USER", json.dumps(user))


def _write_secret(dest, filename, values, check=None):
    """Encrypt for the host and operator keys and add the file to the private flake."""
    recipients = [run('age-keygen', '-y', str(dest/'keys'/f'{name}.age')).stdout.strip() for name in ('host', 'operator')]
    encrypted = run('sops', '--encrypt', '--age', ','.join(recipients), '--input-type', 'json', '--output-type', 'yaml',
                    '/dev/stdin', input=json.dumps(values)).stdout
    if check:
        check(encrypted, dest, run)
    _write(dest/filename, encrypted)
    run('git', '-C', str(dest), 'add', filename)


def prepare_rustdesk_secret(machine, dest, *, menus=None):
    if machine['remote_support']['mode'] != 'unattended' or (dest/'rustdesk.yaml').exists():
        return
    password = prompt_password('RustDesk — постоянна парола, 12–128 знака', minimum=12, maximum=128, menus=menus)
    _write_secret(dest, 'rustdesk.yaml', {'password': password})


def prepare_easytier_secret(machine, dest, *, menus=None):
    if not machine['vpn']['easytier'] or (dest/'easytier.yaml').exists():
        return
    password = prompt_password('EasyTier — тайна на мрежата (network secret)', minimum=1, menus=menus)
    _write_secret(dest, 'easytier.yaml', {'secret': password})


def prepare_agent(machine, dest, *, menus=None):
    """Import the access files once. Delete both files to register the machine again."""
    if machine['agent']['mode'] == 'off':
        return
    if configured(dest):
        check_saved(dest, run)
        # An earlier attempt may have written the files and failed before adding them.
        run('git', '-C', str(dest), 'add', PROFILE, ENCRYPTED)
        return
    if menus is None and (not os.isatty(0) or not os.isatty(2)):
        raise PreparationError("Файловете за nixagent липсват. Пуснете #maintain в интерактивен терминал.")
    label = 'Директория от nixagentctl join-code или pack:'
    path = input(label + ' ') if menus is None else menus.text(label, validate=pack_check).ask()
    if not path:
        raise KeyboardInterrupt
    profile, secret = load_pack(path)
    _write_secret(dest, ENCRYPTED, secret, check_encrypted)
    _write(dest / PROFILE, json.dumps(profile, indent=2, ensure_ascii=False) + "\n")
    run('git', '-C', str(dest), 'add', PROFILE)


def prepare_tailscale_secret(machine, dest, *, menus=None):
    if not machine['vpn']['tailscale_auth_key'] or (dest/'tailscale.yaml').exists():
        return
    key = prompt_password('Tailscale — auth key за първото включване (изтича)', minimum=1, menus=menus)
    _write_secret(dest, 'tailscale.yaml', {'auth-key': key})


def wireguard_secret_action(vpn, dest):
    """What has to happen with wireguard.yaml: nothing, create it, or replace it."""
    if not vpn['wireguard_public_key']:
        return ''
    if not (dest/'wireguard.yaml').exists():
        return 'създаване'
    # A file left by an interrupted replacement belongs to another profile.
    if imported_env(vpn) or not secret_matches(vpn, dest/'wireguard.yaml'):
        return 'замяна'
    return ''


def prepare_wireguard_secret(machine, dest, *, menus=None):
    vpn = machine['vpn']
    # A newly imported .conf replaces the old keys; otherwise a matching file is kept.
    if not wireguard_secret_action(vpn, dest):
        if vpn['wireguard_public_key']:
            # An earlier attempt may have written the file and failed before adding it.
            run('git', '-C', str(dest), 'add', 'wireguard.yaml')
        return
    env = imported_env(vpn)
    if env is None:
        if not os.isatty(0) or not os.isatty(2):
            raise PreparationError("WireGuard ключовете липсват. Пуснете #maintain в интерактивен терминал.")
        label = 'Път до WireGuard .conf файла за записания профил:'
        path = input(label + ' ') if menus is None else menus.text(label).ask()
        if path is None:
            raise KeyboardInterrupt
        env = matching_env(vpn, path)
    # sops keeps *_unencrypted values readable, so the profile can be checked without the keys.
    _write_secret(dest, 'wireguard.yaml', {'env': env, 'profile_unencrypted': profile_digest(vpn)})


def prepare_rdp_secret(machine, dest, *, menus=None):
    if machine['role'] == 'office' or machine['thin_client']['credentials'] != 'sops' or (dest/'rdp.yaml').exists():
        return
    password = prompt_password('RDP — Windows парола (sops)', minimum=1, menus=menus)
    _write_secret(dest, 'rdp.yaml', {'password': password})


def prepare(machine, dest, source, generate_passwords=False, update=False, *, catalog=None, menus=None, nixpkgs=None):
    m = validate_machine(machine)
    dest = check_destination(dest, update)
    flake_path = dest / "flake.nix"
    if update and nixpkgs is None and flake_path.is_file():
        from .system_updates import system_pin
        nixpkgs = system_pin(flake_path.read_text(encoding="utf-8"))
    flake_content = _flake(source, nixpkgs)
    from .upstream import require_upstream_pins, required_upstream
    require_upstream_pins(source, required_upstream(m))
    if m["role"] != "thin" and m["apps"]["packages"]:
        from .software import SoftwareCatalog
        (catalog or SoftwareCatalog(source, nixpkgs)).check_packages(m["apps"]["packages"])
    from .software import require_agent_support, require_vpn_support
    require_vpn_support(source, m["vpn"])
    require_agent_support(source, m["agent"]["mode"])
    for command in (("git",) if update else ("git", "age-keygen", "sops", "mkpasswd")):
        if not shutil.which(command):
            raise PreparationError(f"Missing {command}; use nix run .#configure or nix develop.")
    if update:
        marker = json.loads((dest / ".nix2office.json").read_text())
        if marker.get("user") != m["user"]["name"]:
            raise PreparationError("Changing the login name needs a separate migration or a new deployment; keys/passwords were not changed.")
        prepare_rustdesk_secret(m, dest, menus=menus)
        prepare_rdp_secret(m, dest, menus=menus)
        prepare_easytier_secret(m, dest, menus=menus)
        prepare_tailscale_secret(m, dest, menus=menus)
        prepare_wireguard_secret(m, dest, menus=menus)
        prepare_agent(m, dest, menus=menus)
        _write(dest / "machine.toml", dump_machine(m))
        _write(flake_path, flake_content)
        return dest
    # All validation and overwrite checks precede prompts, key generation and writes.
    passwords = collect_passwords(m["user"]["name"], generate_passwords, menus=menus)
    hashes = {role: run("mkpasswd", "--method=yescrypt", "--stdin", input=passwords[name] + "\n").stdout.strip()
              for role, name in (("office", m["user"]["name"]), ("admin", "admin"))}
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest.mkdir(mode=0o700)
    try:
        (dest / "keys").mkdir(mode=0o700)
        recipients = []
        for name in ("host", "operator"):
            key = dest / "keys" / f"{name}.age"
            run("age-keygen", "-o", str(key))
            key.chmod(0o600)
            recipients.append(run("age-keygen", "-y", str(key)).stdout.strip())
        encrypted = run("sops", "--encrypt", "--age", ",".join(recipients), "--input-type", "json", "--output-type", "yaml", "/dev/stdin", input=json.dumps(hashes)).stdout
        _write(dest / "secrets.yaml", encrypted)
        if generate_passwords:
            _write(dest / "credentials.json", json.dumps(passwords, indent=2) + "\n")
        _write(dest / ".sops.yaml", "creation_rules:\n  - path_regex: secrets\\.yaml$\n    age: " + ",".join(recipients) + "\n")
        _write(dest / ".gitignore", "keys/\ncredentials.json\nresult*\n*.log\n*.nar*\n*.sock\nknown_hosts\n__pycache__/\n")
        _write(dest / "machine.toml", dump_machine(m))
        _write(dest / "host.nix", _host(m["user"]["name"]))
        _write(flake_path, flake_content)
        _write(dest / ".nix2office.json", json.dumps({"version": 1, "user": m["user"]["name"]}) + "\n")
        _write(dest / "README.md", f'''# Private deployment: {m["hostname"]}

Edit machine.toml to choose applications, displayed name, e-mail, keyboard,
workgroup and VPN clients. The login name is guarded against accidental renames.
Then rebuild this private Git flake; do not use path: flakes.

Passwords are SOPS-encrypted yescrypt hashes in secrets.yaml. Private age keys
in keys/ stay outside Git and the Nix store. Entered passwords are not saved;
generated ones are only in the ignored mode-0600 credentials.json.

Samba server mode requires an additional local SMB password after installation:
sudo smbpasswd -a {m["user"]["name"]}
Tailscale sign-in is through Trayscale, or with the SOPS-encrypted auth key in
tailscale.yaml when vpn.tailscale_auth_key is set. ZeroTier networks may need approval in
their controller; removing an ID from TOML does not leave that network.
The keys of the declared WireGuard profile are SOPS-encrypted in wireguard.yaml,
never in machine.toml. Import a new .conf from the VPN menu to replace them.
The EasyTier network secret is SOPS-encrypted in easytier.yaml. To replace it,
remove that file and run maintain again.

The helper prepares configuration only. It does not build, format, install,
enrol VPNs or configure Nextcloud accounts.
''')
        run("git", "-C", str(dest), "init", "-b", "main")
        prepare_rustdesk_secret(m, dest, menus=menus)
        prepare_rdp_secret(m, dest, menus=menus)
        prepare_easytier_secret(m, dest, menus=menus)
        prepare_tailscale_secret(m, dest, menus=menus)
        prepare_wireguard_secret(m, dest, menus=menus)
        prepare_agent(m, dest, menus=menus)
        run("git", "-C", str(dest), "add", ".gitignore", ".sops.yaml", ".nix2office.json", "README.md", "machine.toml", "host.nix", "flake.nix", "secrets.yaml")
    except BaseException:
        # Only this newly created, mode-0700 directory is ever removed on failure.
        shutil.rmtree(dest)
        raise
    return dest


def summary(m):
    u = m["user"]
    roles = {"office": "офис", "hybrid": "офис + RDP thin client", "thin": "само RDP thin client"}
    role = roles.get(m["role"], m["role"])
    office = [] if m["apps"]["office"] == "none" else [m["apps"]["office"]]
    if m["apps"]["artcraft"]:
        office.append("ArtCraft (WordCraft, DeckCraft, GridCraft, PdfCraft)")
    machine = f'Машина: {m["hostname"]} | {m["boot_mode"].upper()}'
    if m["role"] != "thin":
        machine += f' | профил {m["profile"]}'
    print(f'{machine} | роля: {role}')
    print(f'Потребител: {u["name"]} — {u["full_name"]} | e-mail: {u["email"] or "(не е зададен)"}')
    print(f'Диск: {m["disk"]}')
    tc = m["thin_client"]
    clients = kiosk_client_names(tc)
    if m["role"] == "thin":
        if tc["portals"] or any(KIOSK_CLIENTS[name].get("browser") for name in clients):
            print("Браузър за портали и уеб вход: Firefox ESR")
    else:
        print(f'Приложения: {m["apps"]["browser"]}; офис: {" + ".join(office) or "без офис пакет"}; PDF: {m["apps"]["pdf_editor"]}; Nextcloud: {m["apps"]["nextcloud"]}')
    if m["role"] != "office":
        if clients:
            print("Нативни клиенти: " + ", ".join(KIOSK_CLIENTS[name]["label"] for name in clients))
        profiles = ", ".join(f'{p["name"]} ({p["host"]}:{p.get("port", 3389)})' for p in tc["profiles"])
        if profiles:
            print(f'RDP профили: {profiles}; парола: {tc["credentials"]}; пренасочване: {", ".join(tc["redirect"])}')
        if tc["allow_other_account"]:
            print("RDP: разрешен е вход с друг акаунт за готовите профили")
        if tc["allow_personal_connections"]:
            print("RDP: разрешени са лични връзки")
        if m["role"] == "thin":
            if tc["portals"]:
                print("HTTPS портали: " + ", ".join(p["name"] for p in tc["portals"]))
            connections = [p["name"] for p in tc["profiles"] + tc["portals"]] + clients
            first = connections[0]
            print("При вход: меню" if tc["startup"] == "menu"
                  else f'При вход: автоматично отваряне на {tc["startup_profile"] or first}')
        if m["role"] == "thin" and profiles:
            kep = KEP_PROVIDERS.get(tc["kep_provider"], "доставчикът не е зададен")
            print(f'КЕП през RDP: {kep}' if "smartcard" in tc["redirect"] else 'КЕП през RDP: изключен')
            if tc["usb_storage"]:
                print("USB флашки през RDP: автоматично, само за четене")
            print("Папка Shared през RDP: включена")
    rs = m["remote_support"]
    rustdesk = rs["mode"]
    if rs["mode"] != "off":
        rustdesk += " | IP: " + (", ".join(rs["ip_whitelist"]) or "всички (празен списък)")
        rustdesk += " | директен IP: " + ("да" if rs["direct_ip_access"] else "не")
    print("RustDesk — входяща поддръжка: " + rustdesk)
    if m["role"] != "thin":
        print("Comma с готов малък индекс: " + ("включен" if m["tools"]["comma"] else "изключен"))
        print("Допълнителни програми: " + (", ".join(m["apps"]["extra"]) or "няма"))
        if m["apps"]["packages"]:
            print("Пакети от nixpkgs: " + ", ".join(m["apps"]["packages"]))
        print(f'Шрифтове: Microsoft Core={m["fonts"]["microsoft_core"]}; Carlito/Caladea={m["fonts"]["office_fallbacks"]}')
    print(f'Клавиатура: US + BG {m["keyboard"]["bulgarian"]}')
    if m["role"] != "thin":
        print(f'Workgroup: {m["sharing"]["workgroup"]} ({m["sharing"]["mode"]})')
    print('VPN: ' + (', '.join(k for k in ("wireguard", "tailscale", "zerotier", "easytier", "easytier_gui") if m["vpn"][k]) or '(няма)'))
    if m["vpn"]["wireguard_public_key"]:
        print(f'WireGuard профил wg-office: {m["vpn"]["wireguard_endpoint"]}; '
              f'автоматично свързване: {"да" if m["vpn"]["wireguard_autoconnect"] else "не"}')
    if m["vpn"]["tailscale_auth_key"]:
        print("Tailscale: първо включване с auth key (изтича)")
    if m["vpn"]["easytier"]:
        print(f'EasyTier мрежа: {m["vpn"]["easytier_network"]}; IPv4: {m["vpn"]["easytier_ipv4"] or "DHCP"}; '
              'peers: ' + (", ".join(m["vpn"]["easytier_peers"]) or "няма"))
    print(f'Bluetooth: {m["devices"]["bluetooth"]}; unfree firmware: {m["devices"]["unfree_firmware"]}')
    access = "всички IPv4 (0.0.0.0/0)" if m['admin']['network'] == "0.0.0.0/0" else m['admin']['network']
    print('Admin SSH: ' + ('включен, само с ключ, от ' + access if m['admin']['ssh_public_key'] else 'ИЗКЛЮЧЕН'))
    print('CPU governor: ' + m["performance"]["cpu_governor"])


def completion(dest, m, generated=False, update=False):
    print(f'\nПодготвено: {dest / "machine.toml"}')
    print('Няма инсталация или промяна на избрания диск. Няма стартирани VPN връзки.')
    if generated and not update:
        print(f'Генерираните пароли са само локално в {dest / "credentials.json"} (0600).')
    print('Следва: заключи inputs, build и преглед на конфигурацията според README, преди инсталация.')
