"""Field editors shared by install and maintenance dashboards."""
from copy import deepcopy

from .config import AGENT_MODES, ConfigError, DEFAULTS, validate_machine
from .remote_support import edit as edit_remote_support
from .software import package_delta
from .tui import Section, choose_section
from .wireguard import conf_check, import_profile, remove_profile


BROWSERS = {
    "firefox-esr": "Firefox ESR", "chromium": "Chromium", "brave": "Brave",
    "google-chrome": "Google Chrome (unfree)",
}
OFFICE = {
    "libreoffice": "LibreOffice", "onlyoffice": "ONLYOFFICE", "artcraft": "ArtCraft",
    "libreoffice+artcraft": "LibreOffice + ArtCraft",
    "onlyoffice+artcraft": "ONLYOFFICE + ArtCraft", "none": "Без офис пакет",
}
PDF = {
    "none": "Само четец", "pdfarranger": "PDF Arranger", "xournalpp": "Xournal++",
    "both": "PDF Arranger + Xournal++",
}
YES_NO = {True: "Включено", False: "Изключено"}


def choice(q, title, values, current):
    return q.select(title, choices=[q.Choice(label, value=value) for value, label in values.items()],
                    default=current).ask()


def edit_fields(q, title, table, fields, subtitle="Промени само нужните полета."):
    """Esc at an individual field leaves its value unchanged."""
    focus = None
    while True:
        rows = [Section(key, label, values[table[key]]) for key, label, values in fields]
        focus = choose_section(title, subtitle, rows, default=focus)
        if focus is None:
            return
        _, label, values = next(field for field in fields if field[0] == focus)
        value = choice(q, label, values, table[focus])
        if value is not None:
            table[focus] = value


def edit_applications(machine, q, catalog_editor):
    apps = machine["apps"]
    original_packages = apps["extra"] + apps["packages"]
    focus = None
    while True:
        office = apps["office"]
        if apps["artcraft"]:
            office = "artcraft" if office == "none" else office + "+artcraft"
        fields = {
            "browser": ("Браузър", BROWSERS, apps["browser"]),
            "office": ("Офис пакет", OFFICE, office),
            "pdf_editor": ("PDF инструменти", PDF, apps["pdf_editor"]),
        }
        rows = [Section(key, label, values[value]) for key, (label, values, value) in fields.items()]
        selected = apps["extra"] + apps["packages"]
        added, removed = package_delta(original_packages, selected)
        changes = [f"+ {name}" for name in added] + [f"− {name}" for name in removed]
        rows.append(Section("catalog", "Каталог",
                            "\n".join(changes) or ", ".join(selected) or "Търсене и избор на пакети"))
        subtitle = "Запазен избор за преглед · " + ", ".join(changes) if changes else "Основни приложения и каталог."
        focus = choose_section("Приложения", subtitle,
                               rows, default=focus)
        if focus is None:
            return
        if focus == "catalog":
            catalog_editor()
            continue
        label, values, previous = fields[focus]
        value = choice(q, label, values, previous)
        if value is None:
            continue
        if focus == "office":
            apps["artcraft"] = "artcraft" in value.split("+")
            apps["office"] = "none" if value == "artcraft" else value.split("+")[0]
        else:
            apps[focus] = value


def edit_sync(machine, q):
    apps = machine["apps"]
    current = ("both" if apps["nextcloud"] else "drivecraft") if "drivecraft" in apps["extra"] else (
        "nextcloud" if apps["nextcloud"] else "none"
    )
    options = {
        "nextcloud": "Nextcloud · официален клиент", "drivecraft": "DriveCraft · различни доставчици",
        "none": "Изключена",
    }
    if current == "both":
        options["both"] = "Запази текущите два клиента"
    selected = choice(q, "Синхронизация · акаунтът се настройва след вход", options, current)
    if selected is None or selected == current:
        return
    apps["nextcloud"] = selected == "nextcloud"
    apps["extra"] = [name for name in apps["extra"] if name != "drivecraft"]
    if selected == "drivecraft":
        apps["extra"].append("drivecraft")


def edit_desktop(machine, q):
    values = {"bulgarian": machine["keyboard"]["bulgarian"], "boot_splash": machine["boot_splash"]}
    edit_fields(q, "Работна среда", values, (
        ("bulgarian", "Българска клавиатура", {"phonetic": "Фонетична", "bds": "БДС"}),
        ("boot_splash", "Графично зареждане", YES_NO),
    ))
    machine["keyboard"]["bulgarian"] = values["bulgarian"]
    machine["boot_splash"] = values["boot_splash"]


def edit_hardware(machine, q):
    hardware = machine["hardware"]
    governors = {"auto": "Автоматично · избор на ядрото"}
    supported = set(hardware["frequency_governors"])
    governors.update({name: name for name in ("schedutil", "ondemand", "powersave", "performance")
                      if name in supported})
    current = machine["performance"]["cpu_governor"]
    if current not in governors:
        governors[current] = current
    fields = {
        "bluetooth": ("Bluetooth и Blueman", YES_NO),
        "cpu_governor": ("CPU governor", governors),
    }
    values = {**machine["devices"], "cpu_governor": current}
    memory = hardware["memory_mib"]
    bluetooth = "открит" if hardware["bluetooth_detected"] else "няма открит адаптер"
    summary = f'{hardware["cpu"] or "CPU · без данни"} · {memory or "?"} MiB RAM · Bluetooth {bluetooth}'
    edit_fields(q, "Хардуер и оптимизации", values,
                tuple((key, label, options) for key, (label, options) in fields.items()), summary)
    for key in machine["devices"]:
        machine["devices"][key] = values[key]
    machine["performance"]["cpu_governor"] = values["cpu_governor"]


def edit_text(machine, q, section, key, label):
    """Edit one validated text or list value; Esc leaves it unchanged."""
    table = machine[section]
    is_list = isinstance(table[key], list)
    def parse(value):
        return value.replace(",", " ").split() if is_list else value.strip()
    def validate(value):
        trial = deepcopy(DEFAULTS)
        trial["disk"] = "/dev/disk/by-id/ata-EXAMPLE"
        trial[section] = {**table, key: parse(value)}
        try:
            validate_machine(trial)
        except ConfigError as error:
            return str(error)
        return True
    default = ", ".join(table[key]) if is_list else table[key]
    value = q.text(label, default=default, validate=validate).ask()
    if value is None:
        return False
    table[key] = parse(value)
    return True


def easytier_name_check(value):
    if not value.strip():
        return "Въведи име на EasyTier мрежата."
    trial = deepcopy(DEFAULTS)
    trial["disk"] = "/dev/disk/by-id/ata-EXAMPLE"
    trial["vpn"].update(easytier=True, easytier_network=value.strip())
    try:
        validate_machine(trial)
    except ConfigError as error:
        return str(error)
    return True


def set_easytier(vpn, q, enabled):
    """The service needs a network name; switching it off drops its settings."""
    if enabled:
        name = q.text("Име на EasyTier мрежата", default=vpn["easytier_network"],
                      validate=easytier_name_check).ask()
        if name is None:
            return
        vpn["easytier_network"] = name.strip()
    else:
        if (vpn["easytier_peers"] or vpn["easytier_ipv4"]) and not q.confirm(
                "Изключи EasyTier услугата и махни записаните peers и IPv4 от конфигурацията?",
                default=False).ask():
            return
        vpn.update(easytier_network="", easytier_peers=[], easytier_ipv4="")
    vpn["easytier"] = enabled


def vpn_summary(vpn):
    names = [label for key, label in (
        ("wireguard", "WireGuard"), ("tailscale", "Tailscale"), ("zerotier", "ZeroTier"),
        ("easytier", "EasyTier"), ("easytier_gui", "EasyTier GUI"),
    ) if vpn[key]]
    return ", ".join(names) or "Изключени"


def edit_wireguard_profile(vpn, q):
    if vpn["wireguard_public_key"]:
        action = choice(q, "WireGuard профил", {"import": "Замени от .conf файл",
                                                "remove": "Премахни профила"}, "import")
        if action == "remove":
            remove_profile(vpn)
        if action != "import":
            return
    path = q.text("Път до WireGuard .conf файла", validate=conf_check).ask()
    if not path:
        return
    try:
        import_profile(vpn, path)
    except ConfigError as error:
        q.notice(str(error))


def edit_vpn(machine, q):
    vpn = machine["vpn"]
    focus = None
    while True:
        rows = [Section(name, label, YES_NO[vpn[name]]) for name, label in (
            ("wireguard", "WireGuard"), ("tailscale", "Tailscale"), ("zerotier", "ZeroTier"),
        )]
        if vpn["zerotier"]:
            rows.append(Section("zerotier_networks", "ZeroTier мрежи", ", ".join(vpn["zerotier_networks"])))
        if vpn["tailscale"]:
            rows.insert(2, Section("tailscale_auth_key", "Tailscale auth key",
                                   YES_NO[vpn["tailscale_auth_key"]] + " · само за първото включване, изтича"))
        profile = [Section("wireguard_profile", "WireGuard профил wg-office",
                           vpn["wireguard_endpoint"] or "Няма · импорт от .conf файл")]
        if vpn["wireguard_public_key"]:
            profile.append(Section("wireguard_autoconnect", "WireGuard автоматично свързване",
                                   YES_NO[vpn["wireguard_autoconnect"]]))
        if vpn["wireguard"]:
            rows[1:1] = profile
        rows.append(Section("easytier", "EasyTier услуга", YES_NO[vpn["easytier"]]))
        if vpn["easytier"]:
            rows.extend([
                Section("easytier_network", "EasyTier мрежа", vpn["easytier_network"]),
                Section("easytier_peers", "EasyTier peers", ", ".join(vpn["easytier_peers"]) or "Няма"),
                Section("easytier_ipv4", "EasyTier IPv4", vpn["easytier_ipv4"] or "Автоматично (DHCP)"),
            ])
        if machine["role"] != "thin":
            rows.append(Section("easytier_gui", "EasyTier GUI",
                                YES_NO[vpn["easytier_gui"]] + " · отваря се с admin парола"))
        focus = choose_section("VPN", "Промени само нужната настройка.", rows, default=focus)
        if focus is None:
            return
        label = next(row.label for row in rows if row.key == focus)
        if focus == "wireguard_profile":
            edit_wireguard_profile(vpn, q)
        elif focus in ("wireguard", "wireguard_autoconnect", "tailscale", "tailscale_auth_key", "zerotier",
                       "easytier", "easytier_gui"):
            value = choice(q, label, YES_NO, vpn[focus])
            if value is None or value == vpn[focus]:
                continue
            if focus == "easytier":
                set_easytier(vpn, q, value)
                continue
            if focus == "zerotier" and not value and vpn["zerotier_networks"]:
                if not q.confirm("Изключи ZeroTier и махни записаните мрежи от конфигурацията?",
                                 default=False).ask():
                    continue
                vpn["zerotier_networks"] = []
            if focus == "wireguard" and not value and vpn["wireguard_public_key"]:
                if not q.confirm("Изключи WireGuard и махни записания профил от конфигурацията?",
                                 default=False).ask():
                    continue
                remove_profile(vpn)
            if focus == "tailscale" and not value:
                vpn["tailscale_auth_key"] = False
            vpn[focus] = value
        else:
            prompts = {"easytier_peers": "Peers, разделени с интервал (напр. tcp://vpn.example.com:11010)",
                       "easytier_ipv4": "IPv4 в мрежата (напр. 10.144.144.2/24; празно = DHCP)"}
            edit_text(machine, q, "vpn", focus, prompts.get(focus, label))


def edit_samba(machine, q):
    sharing = machine["sharing"]
    modes = {"client": "Достъп до други папки", "both": "Достъп + споделена папка"}
    focus = None
    while True:
        rows = [Section("mode", "Windows споделяне", modes[sharing["mode"]]),
                Section("workgroup", "Workgroup", sharing["workgroup"])]
        if sharing["mode"] == "both":
            rows.extend([Section("folder", "Споделена папка", sharing["folder"]),
                         Section("network", "Разрешена IPv4 мрежа за SMB", sharing["network"]),
                         Section("read_only", "Папка само за четене", YES_NO[sharing["read_only"]])])
        focus = choose_section("SAMBA", "Достъп до Windows папки и споделяне.", rows, default=focus)
        if focus is None:
            return
        label = next(row.label for row in rows if row.key == focus)
        if focus in ("mode", "read_only"):
            value = choice(q, label, modes if focus == "mode" else YES_NO, sharing[focus])
            if value is not None:
                sharing[focus] = value
        else:
            edit_text(machine, q, "sharing", focus, label)


def edit_agent(machine, q):
    mode = choice(q, "Какво може да прави администраторът през nixagent", AGENT_MODES, machine["agent"]["mode"])
    if mode is None:
        return
    machine["agent"]["mode"] = mode
    if mode == "off":
        machine["agent"]["connections"] = False
        return
    connections = choice(q, "Може ли администраторът да вижда активните мрежови връзки при поискване", YES_NO,
                         machine["agent"]["connections"])
    if connections is not None:
        machine["agent"]["connections"] = connections


def files_summary(machine):
    names = (["VPN"] if machine["role"] == "thin" else ["Синхронизация", "VPN", "SAMBA"])
    return ", ".join(names) + f' · RustDesk · {machine["remote_support"]["mode"]}'


def edit_files(machine, q):
    focus = None
    while True:
        office = machine["role"] != "thin"
        entries = [
            *([Section("sync", "Синхронизация")] if office else []),
            Section("vpn", "VPN", vpn_summary(machine["vpn"])),
            *([Section("samba", "SAMBA", "Споделяне на папки с Windows")] if office else []),
            Section("support", "Отдалечена поддръжка", f'RustDesk · {machine["remote_support"]["mode"]}'),
            Section("agent", "Управление с nixagent", AGENT_MODES[machine["agent"]["mode"]]),
        ]
        focus = choose_section("Мрежа и свързаност", "Избери настройка.", entries, default=focus)
        if focus is None:
            return
        {"sync": edit_sync, "vpn": edit_vpn, "samba": edit_samba,
         "support": edit_remote_support, "agent": edit_agent}[focus](machine, q)
