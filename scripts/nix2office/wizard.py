"""Interactive terminal menus; no system changes are made here."""
import copy
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path

from .config import ConfigError, DEFAULTS, enable_standard_extras, validate_machine, validate_public_key
from .deployment import PreparationError, check_destination, summary
from .editors import (
    easytier_name_check, edit_applications, edit_desktop, edit_files, edit_hardware, edit_text, files_summary,
)
from .revisions import Revision, UpdateCheck, pick_explicit_revision, public_revision, revision_report
from .ssh_keys import choose_public_key
from .hardware import describe_inventory, eligible_disks, machine_hardware, probe
from .software import SoftwareCatalog, choose_software, supports_packages
from .tui import Section, TerminalMenus, choose_section
from .upstream import check_updates, selected_packages
from .wireguard import conf_check, import_profile, remove_profile


class Cancelled(Exception):
    pass


def load_inventory(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        required = ("architecture", "cpu", "cpu_vendor", "memory_mib", "threads", "boot_mode", "initrd_modules", "disks")
        if not isinstance(value, dict) or not all(key in value for key in required):
            raise ValueError
        # Validate facts before using them as defaults or menu entries.
        validate_machine({"disk": "/dev/disk/by-id/ata-EXAMPLE", "hardware": machine_hardware(value)})
        if not isinstance(value["architecture"], str) or not isinstance(value["disks"], list):
            raise ValueError
        for d in value["disks"]:
            if not isinstance(d, dict) or not isinstance(d["by_id"], list):
                raise ValueError
            for disk in d["by_id"]:
                validate_machine({"disk": disk})
            if type(d["size_bytes"]) is not int or d["size_bytes"] < 0:
                raise ValueError
            for k in ("model", "transport", "name"):
                if not isinstance(d[k], str) or any(ord(c) < 32 or ord(c) == 127 for c in d[k]):
                    raise ValueError
            for k in ("read_only", "rotational"):
                if type(d[k]) is not bool:
                    raise ValueError
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise ConfigError("Invalid hardware JSON; use an inventory produced by --probe.") from None


def wizard(args, source=None, *, sectioned=False, inventory=None):
    try:
        import questionary
    except ImportError:
        raise PreparationError("Interactive menus need questionary. Use nix run .#configure or nix develop.") from None

    from .draft import Menus
    dest = check_destination(args.output)
    terminal = TerminalMenus(questionary, "Първа инсталация" if sectioned else "Конфигурация")
    q = Menus(terminal, dest, getattr(args, 'draft_scope', None) or args.target or 'local')

    def ask(question):
        answer = question.ask()
        if answer is None:
            raise Cancelled
        return answer

    def select(message, items, default):
        return ask(q.select(message, choices=[q.Choice(label, value=value) for value, label in items], default=default))

    def field(message, default="", section=None, key=None):
        def valid(value):
            if key is None:
                return True
            trial = copy.deepcopy(DEFAULTS)
            trial["disk"] = "/dev/disk/by-id/ata-EXAMPLE"
            if section:
                trial[section][key] = value.strip()
            else:
                trial[key] = value.strip()
            try:
                validate_machine(trial)
                return True
            except ConfigError as error:
                return str(error)
        return ask(q.text(message, default=default, validate=valid)).strip()

    m = copy.deepcopy(DEFAULTS)
    print("\nNix2office — подготовка на конфигурация. Стрелки за избор, Enter за потвърждение, Ctrl+C за отказ.")
    print("Първо проверяваме целевия хардуер; административният компютър може да е различен.\n")
    if inventory is None and args.hardware_json:
        inventory = load_inventory(args.hardware_json)
    elif inventory is None and args.target is not None:
        inventory = probe(args.target, args.ssh_config, args.ssh_socket)
    elif inventory is None:
        method = select("Хардуер на целевата машина:", [
            ("ssh", "Отдалечена машина през вече доверен SSH достъп"),
            ("local", "Този компютър (тук ще се инсталира NixOS)"),
            ("json", "Запазен JSON от --probe"),
            ("manual", "Ръчно, без автоматична препоръка"),
        ], "ssh")
        if method == "ssh":
            inventory = probe(field("SSH alias или user@host:"), args.ssh_config, args.ssh_socket)
        elif method == "local":
            inventory = probe()
        elif method == "json":
            inventory = load_inventory(Path(field("Път до hardware.json:")).expanduser())
    if inventory:
        if inventory["architecture"] != "x86_64":
            raise ConfigError("This machine profile currently supports x86_64 Linux only.")
        advice = describe_inventory(inventory)
        m["hardware"] = machine_hardware(inventory)
        m["profile"] = advice["profile"]
        m["performance"]["cpu_governor"] = advice["cpu_governor"]
        if sectioned:
            m["devices"]["bluetooth"] = bool(inventory.get("bluetooth_detected"))
        m["boot_mode"] = inventory["boot_mode"] if inventory["boot_mode"] in ("bios", "uefi") else "bios"
    recommended_governor = m["performance"]["cpu_governor"]

    def choose_role():
        if sectioned and inventory:
            terminal.details = (f'{inventory["cpu"]} · {inventory["memory_mib"]} MiB RAM · {m["boot_mode"].upper()}\n'
                                f'Подходящи дискове · {len(disks)}\nПрепоръчан профил · {advice["profile"]}')
        try:
            return select("Роля на машината:", [
                ("office", "Офис — пълен локален десктоп"),
                ("hybrid", "Офис + RDP thin client"),
                ("thin", "Киоск — само отдалечени връзки"),
            ], m["role"])
        finally:
            terminal.details = ""

    def choose_profile():
        if m["role"] != "thin":
            m["profile"] = select("Начален профил (пакетите остават избираеми):", [
                ("light", "Light — Firefox ESR, LibreOffice, PDF Arranger"),
                ("standard", "Standard — същите + Xournal++ за PDF бележки"),
            ], m["profile"])
            if not sectioned:
                m["apps"]["pdf_editor"] = "pdfarranger" if m["profile"] == "light" else "both"

    def devices():
        if inventory and not inventory.get("bluetooth_detected"):
            m["devices"]["bluetooth"] = False
            print("Bluetooth: не е открит адаптер; BlueZ/Blueman остават изключени. Може да се включат по-късно в machine.toml.")
        else:
            m["devices"]["bluetooth"] = ask(q.confirm("Открит Bluetooth: включване на BlueZ + Blueman?" if inventory else "Bluetooth + Blueman (няма хардуерна проверка)?", default=bool(inventory)))
        governors = [("auto", "Автоматично — запази избора на ядрото")]
        recommended = recommended_governor
        if recommended != "auto":
            governors.insert(0, (recommended, f"Балансирано — {recommended} (препоръчано за открития драйвер)"))
        if inventory and "performance" in inventory.get("frequency_governors", []):
            governors.append(("performance", "Performance — висока заявена честота; повече консумация и топлина"))
        m["performance"]["cpu_governor"] = select("CPU режим (не е овърклок):", governors, m["performance"]["cpu_governor"])

    def desktop():
        m["keyboard"]["bulgarian"] = select("Българска клавиатура (плюс английска):", [("phonetic", "Фонетична"), ("bds", "БДС")], "phonetic")
        m["boot_splash"] = ask(q.confirm("Графичен splash при зареждане?", default=True))

    disks = eligible_disks(inventory) if inventory else []

    def disk():
        if disks:
            choices = [(d["by_id"][0], f'{d["model"]} | {d["size_bytes"] / 2**30:.1f} GiB | {"HDD" if d["rotational"] else "SSD/flash"} | {d["by_id"][0]}') for d in disks]
            m["disk"] = select("Вътрешен диск (сега НЕ се форматира):", choices, m["disk"] or choices[0][0])
        else:
            m["disk"] = field("Цял вътрешен диск /dev/disk/by-id/... (без USB/partition):", key="disk")
        probed_boot = inventory["boot_mode"] if inventory else None
        if probed_boot in ("bios", "uefi"):
            # The rescue boot mode is authoritative: systemd-boot needs the UEFI runtime,
            # and the installer refuses a BIOS target from a UEFI rescue. Do not offer the
            # mode that would fail later.
            m["boot_mode"] = probed_boot
            label = "UEFI — systemd-boot" if probed_boot == "uefi" else "Legacy BIOS — GRUB"
            print(f"Rescue работи в {'UEFI' if probed_boot == 'uefi' else 'Legacy BIOS'}; използваме {label}.")
        else:
            m["boot_mode"] = select("Начин на зареждане:", [("bios", "Legacy BIOS — GRUB"), ("uefi", "UEFI — systemd-boot")], m["boot_mode"])
    def user():
        m["hostname"] = field("Име на компютъра:", m["hostname"], key="hostname")
        m["user"]["name"] = field("Потребителско име за вход (латиница):", m["user"]["name"], "user", "name")
        m["user"]["full_name"] = field("Име за показване (може на кирилица):", m["user"]["full_name"], "user", "full_name")
        m["user"]["email"] = field("E-mail (незадължителен, само метаданни):", m["user"]["email"], "user", "email")

    def programs():
        if m["role"] != "thin":
            m["apps"]["browser"] = select("Браузър по подразбиране:", [
                ("firefox-esr", "Firefox ESR — препоръчан начален избор"),
                ("chromium", "Chromium"), ("brave", "Brave"),
                ("google-chrome", "Google Chrome — proprietary/unfree"),
            ], m["apps"]["browser"])
            chosen_office = m["apps"]["office"]
            if m["apps"]["artcraft"]:
                chosen_office = "artcraft" if chosen_office == "none" else chosen_office + "+artcraft"
            office = select("Офис приложения (избери пакет или комбинация):", [
                ("libreoffice", "LibreOffice — български интерфейс, Tabbed, Writer/Calc/Impress/Draw"),
                ("onlyoffice", "ONLYOFFICE Desktop Editors — документи, таблици, презентации"),
                ("artcraft", "ArtCraft — WordCraft, DeckCraft, GridCraft, PdfCraft (експериментален)"),
                ("libreoffice+artcraft", "LibreOffice + ArtCraft (експериментален)"),
                ("onlyoffice+artcraft", "ONLYOFFICE + ArtCraft (експериментален)"),
                ("none", "Без офис пакет"),
            ], chosen_office)
            m["apps"]["artcraft"] = "artcraft" in office.split("+")
            m["apps"]["office"] = "none" if office == "artcraft" else office.split("+")[0]
            m["apps"]["pdf_editor"] = select("PDF инструменти (Atril четецът винаги е включен):", [
                ("none", "Без допълнителен PDF редактор"),
                ("pdfarranger", "PDF Arranger — подреждане, разделяне и събиране на страници"),
                ("xournalpp", "Xournal++ — писане и бележки върху PDF"),
                ("both", "PDF Arranger + Xournal++"),
            ], m["apps"]["pdf_editor"])
            m["apps"]["nextcloud"] = ask(q.confirm("Nextcloud клиент с автоматично стартиране?", default=m["apps"]["nextcloud"]))

    def extras():
        choose_software(m, q, SoftwareCatalog(source) if source else None, restore_draft=not sectioned)

    def temporary_apps():
        m["tools"]["comma"] = ask(q.confirm("Comma — временни програми с готов малък индекс (отделен фиксиран nixpkgs)?", default=m["tools"]["comma"]))

    def connections():
        if m["role"] != "office":
            from .thin_client import choose as choose_thin
            choose_thin(m, q, ask)
            from .remote_support import choose as choose_support
            choose_support(m, q, ask)

    def network():
        if m["role"] != "thin":
            m["sharing"]["workgroup"] = field("Windows Workgroup:", "WORKGROUP", "sharing", "workgroup")
            m["sharing"]["mode"] = select("Windows папки:", [("client", "Достъп до папки на други машини"), ("both", "Достъп + споделяне на собствена папка с парола")], "client")
            if m["sharing"]["mode"] == "both":
                m["sharing"]["folder"] = field("Име на споделена папка в Home (латиница):", "Shared", "sharing", "folder")
                m["sharing"]["network"] = field("IPv4 достъп до SMB: мрежа (172.16.16.0/24), IP/32 или всички IPv4 (0.0.0.0/0):", default="0.0.0.0/0", section="sharing", key="network")
                m["sharing"]["read_only"] = ask(q.confirm("Споделената папка само за четене?", default=False))
                print("След инсталация admin задава отделна SMB парола: sudo smbpasswd -a " + m["user"]["name"])
        enabled = ask(q.checkbox("VPN инструменти (Space включва/изключва; може без отметки; добавят се и по-късно с rebuild):", choices=[
            q.Choice("WireGuard — NetworkManager import", value="wireguard", checked=m["vpn"]["wireguard"]),
            q.Choice("Tailscale — отделна услуга + Trayscale GUI", value="tailscale", checked=m["vpn"]["tailscale"]),
            q.Choice("ZeroTier — отделна услуга; настройка през admin/CLI", value="zerotier", checked=m["vpn"]["zerotier"]),
            q.Choice("EasyTier — услуга; мрежата се задава тук", value="easytier", checked=m["vpn"]["easytier"]),
            *([q.Choice("EasyTier GUI — отваря се с admin парола", value="easytier_gui", checked=m["vpn"]["easytier_gui"])]
              if m["role"] != "thin" else []),
        ]))
        for name in ("wireguard", "tailscale", "zerotier", "easytier", "easytier_gui"):
            m["vpn"][name] = name in enabled
        if not m["vpn"]["wireguard"]:
            remove_profile(m["vpn"])
        else:
            path = ask(q.text("WireGuard: път до .conf файл за профил wg-office (празно = без профил):", default="",
                              validate=lambda value: not value.strip() or conf_check(value)))
            if path.strip():
                import_profile(m["vpn"], path)
                m["vpn"]["wireguard_autoconnect"] = ask(q.confirm(
                    "WireGuard: да се свързва автоматично?", default=m["vpn"]["wireguard_autoconnect"]))
            else:
                remove_profile(m["vpn"])
        m["vpn"]["tailscale_auth_key"] = m["vpn"]["tailscale"] and ask(q.confirm(
            "Tailscale: първо включване с auth key? Ключът изтича. Без него входът е през Trayscale.",
            default=m["vpn"]["tailscale_auth_key"]))
        if not m["vpn"]["easytier"]:
            m["vpn"].update(easytier_network="", easytier_peers=[], easytier_ipv4="")
        else:
            m["vpn"]["easytier_network"] = ask(q.text("Име на EasyTier мрежата:", default=m["vpn"]["easytier_network"],
                                                      validate=easytier_name_check)).strip()
            if not edit_text(m, q, "vpn", "easytier_peers", "EasyTier peers, разделени с интервал (може празно):"):
                raise Cancelled
            if not edit_text(m, q, "vpn", "easytier_ipv4", "EasyTier IPv4 (напр. 10.144.144.2/24; празно = DHCP):"):
                raise Cancelled
        m["vpn"]["zerotier_networks"] = []
        if m["vpn"]["zerotier"]:
            while True:
                ids = field("ZeroTier network IDs, разделени с интервал (може празно):").replace(",", " ").split()
                trial = copy.deepcopy(DEFAULTS)
                trial.update(disk=m["disk"] or "/dev/disk/by-id/ata-EXAMPLE", vpn={**m["vpn"], "zerotier_networks": ids})
                try:
                    validate_machine(trial)
                    m["vpn"]["zerotier_networks"] = ids
                    break
                except ConfigError as error:
                    print(str(error))

    def access():
        while True:
            ssh_enabled = ask(q.confirm("Да включа SSH за admin само с публичен ключ?", default=True))
            if ssh_enabled or ask(q.confirm("SSH ще е изключен. Продължавам без отдалечен SSH достъп?", default=False)):
                break
            print("Връщам се към избора за SSH.")
        if ssh_enabled:
            while True:
                try:
                    m["admin"]["ssh_public_key"] = choose_public_key(ask, select, field)
                    break
                except ConfigError as error:
                    print(str(error) + " Връщам се към избора на публичен ключ.")
            access = select("Откъде да е разрешен SSH достъпът за admin?", [
                ("cidr", "Задавам IPv4 мрежа или един IP с /32"),
                ("any", "Отвсякъде — всички IPv4 (0.0.0.0/0)"),
            ], "any")
            m["admin"]["network"] = "0.0.0.0/0" if access == "any" else field("IPv4 CIDR за SSH (напр. 192.168.1.0/24 или 203.0.113.10/32):", m["sharing"]["network"] if m["sharing"]["mode"] == "both" else "0.0.0.0/0", "admin", "network")
        else:
            m["admin"]["ssh_public_key"] = ""
            print("SSH ще е ИЗКЛЮЧЕН след инсталация. Admin ще влиза от локалната конзола.")
        return args.generate_passwords or select("Първоначални пароли за потребителя и admin:", [
            (False, "Въвеждам ги скрито в терминала; не се записват като текст"),
            (True, "Генерирай случайни; само локално в credentials.json (0600)"),
        ], False)

    if sectioned:
        # Defaults are the recommendations of this probe, including the PDF
        # tools. The dashboard can accept them without replaying related prompts.
        if m["profile"] == "standard":
            m["apps"]["pdf_editor"] = "both"
        from .thin_client import edit_connections

        return install_sections(m, dest, q, inventory, disks, choose_role, {
            "profile": choose_profile, "devices": lambda: edit_hardware(m, terminal),
            "machine": disk, "user": user,
            "desktop": lambda: edit_desktop(m, terminal),
            "comma": temporary_apps, "files": lambda: edit_files(m, terminal), "access": access,
            "connections": lambda: edit_connections(m, terminal),
        }, ask, source=source, generate_passwords=args.generate_passwords,
            revision_options=getattr(args, "revision_options", None), nixpkgs=getattr(args, "nixpkgs", None))

    m["role"] = choose_role()
    choose_profile()
    devices()
    disk()
    user()
    programs()
    if m["role"] != "thin":
        extras()
        temporary_apps()
    connections()
    desktop()
    network()
    generated = access()
    m = validate_machine(m)
    print("\nПреглед преди подготовка:")
    terminal.details = installation_report(m, dest, source)
    if not ask(q.confirm("Да подготвя частния flake и SOPS тайните? Дискът не се променя.", default=True)):
        raise Cancelled
    return m, dest, generated


def installation_report(machine, dest, source=None):
    report = StringIO()
    with redirect_stdout(report):
        summary(machine)
    pin = f"\nРевизия за build: {source}" if source else ""
    return report.getvalue() + pin + f"\nЛокална директория: {dest}"


def install_sections(machine, dest, menus, inventory, disks, choose_role, editors, ask, *,
                     source=None, generate_passwords=False, revision_options=None, nixpkgs=None):
    """Keep accepted sections in the draft and prepare only from a reviewed plan."""
    snapshot_key = "_install_sections"
    roles = {"office": "Office", "hybrid": "Hybrid", "thin": "Thin/Kiosk"}
    disk_ids = {d["by_id"][0] for d in disks}
    if len(disk_ids) == 1:
        machine["disk"] = next(iter(disk_ids))
    access_selected = False
    connections_selected = False
    generated = False
    revision = Revision(source, nixpkgs) if source else None
    revision_options = revision_options or UpdateCheck("")
    launcher_source = revision_options.current.source if revision_options.current else source
    saved = menus.answers.get(snapshot_key)
    if isinstance(saved, dict) and isinstance(saved.get("machine"), dict):
        stored = saved["machine"]
        role = stored.get("role")
        # A partial plan may still need a disk or a role-specific connection.
        has_connections = saved.get("connections") is True
        if isinstance(role, str) and role in roles:
            try:
                restored = validate_machine({
                    **stored, "hardware": machine["hardware"],
                    "boot_mode": machine["boot_mode"],
                    "disk": stored.get("disk") or "/dev/disk/by-id/ata-EXAMPLE",
                    "role": role if has_connections else "office",
                })
            except ConfigError:
                print("Записаната чернова е невалидна. Използвам проверените настройки на хардуера.")
            else:
                restored["role"] = role
                saved_disk = stored.get("disk")
                restored["disk"] = saved_disk if saved_disk in disk_ids else ""
                if saved_disk and not restored["disk"]:
                    print("Дискът от черновата не е сред наличните. Избери целевия диск отново.")
                governor = restored["performance"]["cpu_governor"]
                if inventory and governor not in inventory.get("frequency_governors", []) + ["auto"]:
                    restored["performance"] = machine["performance"]
                if inventory and not inventory.get("bluetooth_detected"):
                    restored["devices"]["bluetooth"] = False
                access_selected = saved.get("access") is True
                connections_selected = has_connections
                generated = saved.get("generated") is True
                machine.update(restored)
                # An older draft may hold choices which no longer have a menu item.
                enable_standard_extras(machine)
                if source == launcher_source and (override := saved.get("revision")):
                    try:
                        revision = Revision(public_revision(override), nixpkgs)
                    except (ConfigError, AttributeError):
                        pass
    generated = generated or generate_passwords
    previous_role = machine["role"]
    machine["role"] = choose_role()
    if machine["role"] != previous_role:
        machine["thin_client"] = copy.deepcopy(DEFAULTS["thin_client"])
        if machine["role"] == "thin":
            machine["thin_client"]["startup"] = "menu"
        connections_selected = False

    def checkpoint():
        menus.remember(snapshot_key, {
            "machine": copy.deepcopy(machine), "access": access_selected,
            "connections": connections_selected, "generated": generated,
            "revision": (revision.source.rsplit("/", 1)[-1]
                         if revision and revision.source != launcher_source else None),
        })

    page = "review"
    message = ""
    catalog_support = {}
    checked_packages = {}
    checkpoint()
    while True:
        role = machine["role"]
        missing = []
        if not machine["disk"]:
            missing.append("диск")
        if not access_selected:
            missing.append("администраторски достъп")
        if role != "office" and not connections_selected:
            missing.append("отдалечена връзка")
        sections = [
            Section("system", "Система", revision_options.label(revision.source) if revision else "Ревизията на помощника"),
            Section("machine", "Компютър и диск" if machine["disk"] else "! Компютър и диск",
                    f"{machine['boot_mode'].upper()} · {machine['disk'] or 'избери диск'}"),
            Section("user", "Потребител", f"{machine['hostname']} · {machine['user']['name']}"),
            Section("access", "Администраторски достъп" if access_selected else "! Администраторски достъп",
                    ("SSH с ключ" if machine["admin"]["ssh_public_key"] else "Само локален достъп")
                    if access_selected else "Избери SSH или локален достъп"),
            Section("desktop", "Работна среда", f"US + BG · {machine['keyboard']['bulgarian']}"),
        ]
        if role != "thin":
            packages = machine["apps"]["extra"] + machine["apps"]["packages"]
            office = machine["apps"]["office"]
            if machine["apps"]["artcraft"]:
                office = "ArtCraft" if office == "none" else f"{office} + ArtCraft"
            sections.extend([
                Section("programs", "Приложения", f"{machine['apps']['browser']} · {office}"
                        + (f"\nДопълнителни · {', '.join(packages)}" if packages else "")),
            ])
        sections.append(Section("files", "Мрежа и свързаност", files_summary(machine)))
        if role != "office":
            sections.append(Section("connections", "Отдалечени връзки" if connections_selected else "! Отдалечени връзки",
                                    "Профили за отдалечена работа" if connections_selected else "Добави връзка"))
        sections.extend([
            Section("advanced", "Разширени", "Хардуер, профил и временни приложения"),
        ])
        sections.append(Section("review", "Преглед", "Попълни " + ", ".join(missing) if missing else "Готово за преглед и build"))
        if page == "review" and missing:
            page = "machine" if "диск" in missing else "access" if not access_selected else "connections"
        hardware = f"{inventory['memory_mib']} MiB RAM · {machine['boot_mode'].upper()}" if inventory else "Ръчна конфигурация"
        page = choose_section("Първа инсталация", message or hardware, sections, default=page)
        message = ""
        if page is None:
            raise Cancelled
        menus.q.section = next(item.label for item in sections if item.key == page)
        menus.q.details = ""
        if page == "review":
            if missing:
                message = "Попълни " + ", ".join(missing)
                continue
            try:
                plan = validate_machine(machine)
            except ConfigError as error:
                message = str(error)
                continue
            menus.q.details = installation_report(plan, dest)
            if revision:
                names = selected_packages(plan)
                package_key = (revision.source, tuple(names))
                if names and package_key not in checked_packages:
                    try:
                        with menus.q.operation("Проверка за обновявания извън nixpkgs"):
                            updates, lines = check_updates(revision.source, plan, names)
                    except ConfigError:
                        updates, lines = {}, ["Проверката за пакети извън nixpkgs е недостъпна."]
                    checked_packages[package_key] = updates, lines
                updates, lines = checked_packages.get(package_key, ({}, []))
                if lines:
                    menus.q.details = "\n".join(lines)
                if updates:
                    if menus.q.confirm("Включи предлаганите версии на пакетите в инсталацията?", default=True).ask() is True:
                        plan["apps"]["upstream_pins"].update(updates)
                menus.q.details = installation_report(plan, dest) + ("\n" + "\n".join(lines) if lines else "")
                try:
                    catalog = SoftwareCatalog(revision.source, nixpkgs)
                    if role != "thin" and plan["apps"]["packages"]:
                        if revision.source not in catalog_support:
                            catalog_support[revision.source] = supports_packages(revision.source)
                        if not catalog_support[revision.source]:
                            raise ConfigError("Избраната ревизия не поддържа пакети от търсенето. Смени я в „Система“ или махни тези пакети.")
                        catalog.check_packages(plan["apps"]["packages"])
                except ConfigError as error:
                    message = str(error)
                    continue
                menus.q.details += "\n" + revision_report(revision, plan)
            try:
                prepare_build = ask(menus.q.confirm(
                    "Да запазя конфигурацията и да подготвя build? Изтриването се потвърждава отделно.",
                    default=False,
                ))
            except Cancelled:
                prepare_build = False
            if prepare_build:
                return plan, dest, generated, revision.source if revision else None
            continue
        before = copy.deepcopy(machine)
        previous_answers = copy.deepcopy(menus.answers)
        try:
            if page == "system":
                system = [
                    Section("info", "Избрана база и версии", "Виж точните версии на избраните приложения."),
                    Section("custom", "Посочи точна Git ревизия", "Пълният идентификатор на Nix2office."),
                ]
                options = {option.source: option for option in revision_options.newer}
                if revision_options.current:
                    options[revision_options.current.source] = revision_options.current
                system.extend(Section(item.source, item.label, "Избери база за каталога и build-а.")
                              for item in options.values() if item.source != revision.source)
                if source and source not in options and revision and revision.source != source:
                    system.append(Section("reset", "Върни началната ревизия"))
                action = choose_section("Система", "Ревизията определя каталога и build-а.", system)
                if action == "info" and revision:
                    menus.q.notice(revision_report(revision, machine))
                    menus.q.confirm("Върни се към секциите", default=True).ask()
                elif action == "reset":
                    revision = Revision(source, nixpkgs)
                elif action in options:
                    revision = Revision(action, nixpkgs)
                    message = f"Избрана ревизия · {options[action].label}"
                elif action == "custom":
                    if new_source := pick_explicit_revision(menus.q):
                        candidate = Revision(new_source, nixpkgs)
                        message = f"Избрана ревизия · {candidate.label} · {candidate.base}"
                        revision = candidate
            elif page == "programs":
                catalog = SoftwareCatalog(revision.source, nixpkgs) if revision else None
                edit_applications(machine, menus.q, lambda: choose_software(machine, menus.q, catalog))
            elif page == "advanced":
                action = choose_section("Разширени", "Настройки по избор.", [
                    Section("devices", "Хардуер и оптимизации"),
                    *([Section("profile", "Хардуерен профил"), Section("comma", "Временни програми")]
                      if role != "thin" else []),
                ])
                if action:
                    editors[action]()
            else:
                result = editors[page]()
                if page == "access":
                    generated = result
                    access_selected = True
                elif page == "connections":
                    connections_selected = connections_selected or result
        except (Cancelled, ConfigError) as error:
            machine.clear()
            machine.update(before)
            menus.answers = previous_answers
            checkpoint()
            message = str(error) or "Секцията е затворена. Потвърдените настройки са запазени."
        else:
            checkpoint()
