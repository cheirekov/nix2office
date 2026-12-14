"""Configure the selected kiosk connections and RDP settings."""
from copy import deepcopy

from .config import (
    AWS_WORKSPACES_PROFILE, ConfigError, KEP_PROVIDERS, KIOSK_CLIENTS,
    kiosk_client_names, text, validate_connection_name, validate_machine, validate_portal_url,
)
from .editors import YES_NO, choice, edit_fields
from .tui import Section, choose_section


def parse_remote_apps(text):
    """Comma-separated RemoteApp entries; spaces are kept and quotes are optional."""
    entries = []
    for part in text.split(','):
        entry = part.strip()
        if len(entry) >= 2 and entry[0] == entry[-1] and entry[0] in ('"', "'"):
            entry = entry[1:-1].strip()
        if entry:
            entries.append(entry)
    return entries


def _field(q, ask, label, check, default=""):
    def valid(value):
        try:
            check(value.strip())
        except ConfigError as error:
            return str(error)
        return True

    return ask(q.text(label, default=default, validate=valid)).strip()


def _required_text(value, label):
    if not text(value, label):
        raise ConfigError(f"{label} е задължително поле.")


def _rdp_host(value):
    _required_text(value, "Windows хост")
    if any(char.isspace() for char in value):
        raise ConfigError("Въведи IP адрес или име на хост, без интервали.")


def _rdp_port(value):
    if value and (not value.isascii() or not value.isdecimal() or len(value) > 5
                  or not 1 <= int(value) <= 65535):
        raise ConfigError("Портът трябва да е цяло число от 1 до 65535.")


def _add_rdp_profiles(tc, names, q, ask):
    while not tc["profiles"] or ask(q.confirm(
        f'Добави още един RDP профил ({len(tc["profiles"]) + 1})?', default=False,
    )):
        prefix = f'RDP {len(tc["profiles"]) + 1} · '
        name = _field(q, ask, f"{prefix}Име на профила (латиница):",
                      lambda value: validate_connection_name(value, names))
        host = _field(q, ask, f"{prefix}Windows хост (IP или име):", _rdp_host)
        user = _field(q, ask, f"{prefix}Windows потребител:",
                      lambda value: _required_text(value, "Windows потребител"))
        port = _field(q, ask, f"{prefix}Порт (Enter = 3389):", _rdp_port, "3389")
        apps = ask(q.text(f"{prefix}RemoteApp (пълен път или alias, разделени със запетая; може празно):"))
        tc["profiles"].append({
            "name": name, "host": host, "user": user, "port": int(port or "3389"),
            "remote_apps": parse_remote_apps(apps),
        })
        names.add(name)


def _add_portals(tc, names, q, ask):
    while not tc["portals"] or ask(q.confirm(
        f'Добави още един HTTPS портал ({len(tc["portals"]) + 1})?', default=False,
    )):
        prefix = f'HTTPS {len(tc["portals"]) + 1}'
        name = _field(q, ask, f"{prefix} · Име на портала (латиница):",
                      lambda value: validate_connection_name(value, names))
        url = _field(q, ask, f"{prefix} · Адрес на портала (https://…):", validate_portal_url)
        tc["portals"].append({"name": name, "url": url})
        names.add(name)


def _choose_kiosk_startup(tc, q, ask):
    tc["startup"] = ask(q.select("При вход в киоска:", choices=[
        q.Choice("Покажи менюто за връзки", value="menu"),
        q.Choice("Отвори избрана връзка автоматично", value="auto"),
    ], default="menu"))
    tc["startup_profile"] = ""
    if tc["startup"] == "auto":
        choices = [
            q.Choice(f'{label} — {profile["name"]}', value=profile["name"])
            for label, profiles in (("RDP", tc["profiles"]), ("HTTPS", tc["portals"]))
            for profile in profiles
        ] + [
            q.Choice(KIOSK_CLIENTS[name]["label"], value=name)
            for name in kiosk_client_names(tc)
        ]
        tc["startup_profile"] = choices[0].value if len(choices) == 1 else ask(q.select(
            "Коя връзка да се отвори автоматично?", choices=choices,
        ))


def choose(machine, q, ask):
    tc = machine["thin_client"]
    is_kiosk = machine["role"] == "thin"
    names = {profile["name"] for profile in tc["profiles"] + tc["portals"]}
    if is_kiosk:
        enabled = kiosk_client_names(tc)
        choices = [
            q.Choice("Директен RDP към Windows (FreeRDP)", value="rdp", checked=bool(tc["profiles"]) or not (tc["portals"] or enabled)),
            q.Choice("HTTPS портал", value="https", checked=bool(tc["portals"])),
        ] + [
            q.Choice(client["label"], value=name, checked=name in enabled)
            for name, client in KIOSK_CLIENTS.items()
        ]
        selected = ask(q.checkbox(
            "Връзки на киоска (Space избира, Enter продължава):", choices=choices,
            validate=lambda values: bool(values) or "Избери поне един вид връзка.",
        ))
        tc["aws_workspaces"] = AWS_WORKSPACES_PROFILE in selected
        tc["native_clients"] = [name for name in selected if name in KIOSK_CLIENTS and name != AWS_WORKSPACES_PROFILE]
        if "rdp" not in selected:
            tc["profiles"] = []
            tc["redirect"] = []
        if "https" not in selected:
            tc["portals"] = []
        names = {profile["name"] for profile in tc["profiles"] + tc["portals"]}
        names.update(kiosk_client_names(tc))
        if "rdp" in selected:
            _add_rdp_profiles(tc, names, q, ask)
            _choose_rdp_settings(tc, q, ask, is_kiosk=True)
        if "https" in selected:
            _add_portals(tc, names, q, ask)
        _choose_kiosk_startup(tc, q, ask)
    else:
        _add_rdp_profiles(tc, names, q, ask)
        _choose_rdp_settings(tc, q, ask, is_kiosk=False)
        tc["native_clients"] = ask(q.checkbox(
            "Допълнителни клиенти за отдалечени връзки (Space избира):",
            choices=[
                q.Choice(client["label"], value=name, checked=name in tc["native_clients"])
                for name, client in KIOSK_CLIENTS.items() if client.get("hybrid")
            ],
        ))
    return machine


def _choose_rdp_settings(tc, q, ask, *, is_kiosk):
    interactive_label = ('Интерактивно (не се записва)' if is_kiosk else
                         'Графичен диалог за паролата (не се записва)')
    tc['credentials'] = ask(q.select('RDP парола:', choices=[
        q.Choice(interactive_label, value='interactive'),
        q.Choice('sops-nix криптирана', value='sops'),
    ], default=tc['credentials']))
    tc['allow_other_account'] = ask(q.confirm(
        'Разреши „Вход с друг акаунт“ за готовите RDP профили?',
        default=tc['allow_other_account'],
    ))
    tc['allow_personal_connections'] = ask(q.confirm(
        'Разреши добавяне и редактиране на лични RDP връзки?',
        default=tc['allow_personal_connections'],
    ))
    if is_kiosk:
        tc['usb_storage'] = ask(q.confirm(
            'USB флашки в Windows RDP? Флашките са само за четене.',
            default=tc['usb_storage'],
        ))
        use_kep = ask(q.confirm('Ще се използва ли КЕП през Windows RDP?', default=bool(tc['kep_provider'])))
        tc['kep_provider'] = ask(q.select('Доставчик на КЕП:', choices=[
            q.Choice(label, value=provider) for provider, label in KEP_PROVIDERS.items()
        ], default=tc['kep_provider'] or 'unspecified')) if use_kep else ''
    redirects = [
        q.Choice('Clipboard', value='clipboard', checked='clipboard' in tc['redirect']),
        q.Choice('Аудио', value='audio', checked='audio' in tc['redirect']),
        q.Choice('Папка Shared', value='drives', checked='drives' in tc['redirect']),
        q.Choice('USB', value='usb', checked='usb' in tc['redirect']),
    ]
    if is_kiosk:
        print('Папката Shared е постоянно достъпна през RDP.')
        redirects = [choice for choice in redirects
                     if choice.value != 'drives' and (not tc['usb_storage'] or choice.value != 'usb')]
    if is_kiosk:
        devices = ask(q.checkbox('Пренасочване на устройства:', choices=redirects))
        tc['redirect'] = (['smartcard'] if tc['kep_provider'] else []) + devices
    else:
        redirects.insert(0, q.Choice('Смарткарта (КЕП)', value='smartcard', checked='smartcard' in tc['redirect']))
        tc['redirect'] = ask(q.checkbox('Пренасочване на устройства:', choices=redirects))
    tc['fullscreen'] = ask(q.confirm('Пълен екран за RDP сесията?', default=is_kiosk))
    if any(profile.get('remote_apps') for profile in tc['profiles']):
        tc['unicode_keyboard'] = ask(q.confirm(
            'RemoteApp: Unicode вход от локалната подредба (Alt+Shift за BG/EN)?',
            default=True,
        ))


class Back(Exception):
    """Cancel the current connection operation."""


def _ask(prompt):
    value = prompt.ask()
    if value is None:
        raise Back
    return value


def _profile_editor(q, tc, kind, current):
    label = "RDP профил" if kind == "profiles" else "HTTPS портал"
    original = current or {}
    draft = dict(original)
    names = {p["name"] for key in ("profiles", "portals") for p in tc[key] if p is not current}
    names.update(kiosk_client_names(tc))
    fields = {"name": ("Име", lambda value: validate_connection_name(value, names))}
    if kind == "profiles":
        draft.setdefault("port", 3389)
        fields.update({
            "host": ("Windows хост", _rdp_host),
            "user": ("Windows потребител", lambda value: _required_text(value, "Windows потребител")),
            "port": ("Порт", _rdp_port),
            "remote_apps": ("RemoteApp · списък с имена или пътища", lambda value: None),
        })
    else:
        fields["url"] = ("HTTPS адрес", validate_portal_url)
    focus = None
    def display(key):
        value = draft.get(key, "")
        return ", ".join(value) if isinstance(value, list) else str(value)
    while True:
        missing = [key for key in fields if key != "remote_apps" and not draft.get(key)]
        rows = [Section(key, ("! " if key in missing else "") + title, display(key))
                for key, (title, _) in fields.items()]
        rows.append(Section("save", "Запази", "Попълни задължителните полета." if missing else "Готово"))
        if current:
            rows.append(Section("remove", "Премахни"))
        focus = choose_section(label, draft.get("name", "Нова връзка"), rows, default=focus)
        if focus is None:
            return
        if focus == "save":
            if missing:
                focus = missing[0]
                continue
            if current is None:
                tc[kind].append(draft)
                if kind == "profiles" and not any(p.get("remote_apps") for p in tc[kind][:-1]):
                    if draft.get("remote_apps"):
                        tc["unicode_keyboard"] = True
            else:
                if tc["startup_profile"] == current["name"]:
                    tc["startup_profile"] = draft["name"]
                current.update(draft)
            return
        if focus == "remove":
            if _ask(q.confirm(f'Премахни „{current["name"]}“?', default=False)):
                tc[kind].remove(current)
                if tc["startup_profile"] == current["name"]:
                    tc.update(startup="menu", startup_profile="")
                return
        else:
            title, validate = fields[focus]
            try:
                value = _field(q, _ask, title, validate, display(focus))
            except Back:
                continue
            if focus == "port":
                value = int(value or "3389")
            elif focus == "remote_apps":
                value = parse_remote_apps(value)
            draft[focus] = value


def edit_connections(machine, q):
    is_kiosk = machine["role"] == "thin"
    tc = deepcopy(machine["thin_client"])
    focus, status = None, ""
    had_rdp = bool(tc["profiles"])
    while True:
        rows = []
        kinds = ("profiles", "portals") if is_kiosk else ("profiles",)
        for kind in kinds:
            suffix = "RDP профил" if kind == "profiles" else "HTTPS портал"
            rows.extend(Section(f"{kind}:{i}", p["name"], p.get("host") or p.get("url"))
                        for i, p in enumerate(tc[kind]))
            rows.append(Section(f"{kind}:new", f"Добави {suffix}"))
        if tc["profiles"]:
            rows.extend([Section("options", "RDP настройки", tc["credentials"]),
                         Section("devices", "Пренасочване на устройства", ", ".join(tc["redirect"]))])
            if is_kiosk:
                rows.append(Section("usb_kep", "Флашки и КЕП"))
        rows.append(Section("clients", "Допълнителни клиенти", ", ".join(kiosk_client_names(tc))))
        if is_kiosk and (tc["profiles"] or tc["portals"] or kiosk_client_names(tc)):
            rows.append(Section("startup", "При вход", tc["startup_profile"] or tc["startup"]))
        rows.append(Section("done", "Запази връзките"))
        focus = choose_section("Отдалечени връзки", status or "Избери профил или добави нов.", rows, default=focus)
        status = ""
        if focus is None:
            return False
        previous = deepcopy(tc)
        try:
            if focus == "done":
                if is_kiosk and had_rdp and not tc["profiles"]:
                    tc.update(credentials="interactive", allow_other_account=False, allow_personal_connections=False,
                              usb_storage=False, kep_provider="", redirect=[])
                validate_machine({**machine, "disk": machine["disk"] or "/dev/disk/by-id/ata-EXAMPLE",
                                  "thin_client": tc})
                machine["thin_client"] = tc
                return True
            if ":" in focus:
                kind, index = focus.split(":", 1)
                _profile_editor(q, tc, kind, None if index == "new" else tc[kind][int(index)])
                if is_kiosk and not had_rdp and tc["profiles"]:
                    tc["fullscreen"] = True
                    tc["redirect"] = [name for name in tc["redirect"] if name not in ("smartcard", "drives")]
                    had_rdp = True
            elif focus == "options":
                edit_fields(q, "RDP настройки", tc, (
                    ("credentials", "Windows парола", {"interactive": "Интерактивен вход", "sops": "Криптирана в SOPS"}),
                    ("allow_other_account", "Вход с друг акаунт", YES_NO),
                    ("allow_personal_connections", "Лични връзки", YES_NO),
                    ("fullscreen", "Пълен екран", YES_NO),
                    ("unicode_keyboard", "RemoteApp · Unicode вход", YES_NO),
                    ("gfx", "Графика", {"auto": "Автоматично", "rfx": "RFX", "software": "Софтуерна"}),
                ))
            elif focus == "usb_kep":
                edit_fields(q, "Флашки и КЕП", tc, (
                    ("usb_storage", "Флашки · само за четене", YES_NO),
                    ("kep_provider", "КЕП", {"": "Изключен", **KEP_PROVIDERS}),
                ))
                if tc["usb_storage"] != previous["usb_storage"] and tc["usb_storage"] and "usb" in tc["redirect"]:
                    tc["redirect"].remove("usb")
                if tc["kep_provider"] != previous["kep_provider"]:
                    if tc["kep_provider"] and "smartcard" not in tc["redirect"]:
                        tc["redirect"].insert(0, "smartcard")
                    if not tc["kep_provider"] and "smartcard" in tc["redirect"]:
                        tc["redirect"].remove("smartcard")
            elif focus == "devices":
                redirects = {
                    "clipboard": "Clipboard", "audio": "Аудио", "drives": "Папка Shared",
                    "usb": "USB", "smartcard": "Смарткарта",
                }
                if is_kiosk:
                    del redirects["drives"], redirects["smartcard"]
                    if tc["usb_storage"]:
                        del redirects["usb"]
                tc["redirect"] = _ask(q.checkbox("Пренасочване на устройства:", choices=[
                    q.Choice(label, value=name, checked=name in tc["redirect"]) for name, label in redirects.items()
                ]))
                if is_kiosk and tc["kep_provider"]:
                    tc["redirect"].insert(0, "smartcard")
            elif focus == "clients":
                enabled = _ask(q.checkbox("Допълнителни клиенти:", choices=[
                    q.Choice(client["label"], value=name, checked=name in kiosk_client_names(tc))
                    for name, client in KIOSK_CLIENTS.items() if is_kiosk or client.get("hybrid")
                ]))
                tc["aws_workspaces"] = AWS_WORKSPACES_PROFILE in enabled
                tc["native_clients"] = [name for name in enabled if name != AWS_WORKSPACES_PROFILE]
                if previous["startup_profile"] in kiosk_client_names(previous) and previous["startup_profile"] not in enabled:
                    tc.update(startup="menu", startup_profile="")
            elif focus == "startup":
                _choose_kiosk_startup(tc, q, _ask)
        except Back:
            tc = previous
        except ConfigError as error:
            tc = previous
            status = str(error)
