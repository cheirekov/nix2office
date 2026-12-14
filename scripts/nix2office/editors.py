"""Field editors shared by install and maintenance dashboards."""
from copy import deepcopy

from .config import ConfigError, DEFAULTS, validate_machine
from .software import package_delta
from .tui import Section, choose_section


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
    apps, fonts = machine["apps"], machine["fonts"]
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
            "office_fallbacks": ("Carlito и Caladea", YES_NO, fonts["office_fallbacks"]),
            "microsoft_core": ("Microsoft Core Fonts (unfree, собствен лиценз)", YES_NO, fonts["microsoft_core"]),
        }
        rows = [Section(key, label, values[value]) for key, (label, values, value) in fields.items()]
        selected = apps["extra"] + apps["packages"]
        added, removed = package_delta(original_packages, selected)
        changes = [f"+ {name}" for name in added] + [f"− {name}" for name in removed]
        rows.append(Section("catalog", "Каталог",
                            "\n".join(changes) or ", ".join(selected) or "Търсене и избор на пакети"))
        subtitle = "Запазен избор за преглед · " + ", ".join(changes) if changes else (
            "Основни приложения, съвместимост с документи и каталог."
        )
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
            (fonts if focus in fonts else apps)[focus] = value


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
        "unfree_firmware": ("Допълнителен unfree firmware", YES_NO),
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


def edit_network(machine, q):
    sharing, vpn = machine["sharing"], machine["vpn"]
    focus = None
    while True:
        rows = [Section(name, label, YES_NO[vpn[name]]) for name, label in (
            ("wireguard", "WireGuard"), ("tailscale", "Tailscale"), ("zerotier", "ZeroTier"),
        )]
        if vpn["zerotier"]:
            rows.append(Section("zerotier_networks", "ZeroTier мрежи", ", ".join(vpn["zerotier_networks"])))
        if machine["role"] != "thin":
            rows.extend([Section("mode", "Windows споделяне", sharing["mode"]),
                         Section("workgroup", "Workgroup", sharing["workgroup"])])
            if sharing["mode"] == "both":
                rows.extend([Section("folder", "Споделена папка", sharing["folder"]),
                             Section("network", "Разрешена IPv4 мрежа за SMB", sharing["network"]),
                             Section("read_only", "Папка само за четене", YES_NO[sharing["read_only"]])])
        focus = choose_section("Мрежа и споделяне", "Промени само нужната настройка.", rows, default=focus)
        if focus is None:
            return
        label = next(row.label for row in rows if row.key == focus)
        if focus == "mode":
            value = choice(q, label, {"client": "Достъп до други папки", "both": "Достъп + споделена папка"}, sharing[focus])
            if value is not None:
                sharing[focus] = value
        elif focus in ("wireguard", "tailscale", "zerotier", "read_only"):
            table = vpn if focus in vpn else sharing
            value = choice(q, label, YES_NO, table[focus])
            if value is not None:
                if focus == "zerotier" and not value and vpn["zerotier_networks"]:
                    if not q.confirm("Изключи ZeroTier и махни записаните мрежи от конфигурацията?",
                                     default=False).ask():
                        continue
                    vpn["zerotier_networks"] = []
                table[focus] = value
        else:
            section = "vpn" if focus in vpn else "sharing"
            table = machine[section]
            def parse(value):
                return value.replace(",", " ").split() if focus == "zerotier_networks" else value.strip()
            def validate(value):
                trial = deepcopy(DEFAULTS)
                trial["disk"] = "/dev/disk/by-id/ata-EXAMPLE"
                trial[section] = {**table, focus: parse(value)}
                try:
                    validate_machine(trial)
                except ConfigError as error:
                    return str(error)
                return True
            current = table[focus]
            default = ", ".join(current) if isinstance(current, list) else current
            value = q.text(label, default=default, validate=validate).ask()
            if value is not None:
                table[focus] = parse(value)


def edit_files(machine, q):
    while True:
        action = choose_section("Файлове и мрежа" if machine["role"] != "thin" else "Мрежа",
                                "Избери настройка.", [
            *([Section("sync", "Синхронизация")] if machine["role"] != "thin" else []),
            Section("network", "Споделяне и VPN" if machine["role"] != "thin" else "VPN"),
        ])
        if action is None:
            return
        if action == "sync":
            edit_sync(machine, q)
        elif action == "network":
            edit_network(machine, q)
