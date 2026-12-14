#!/usr/bin/env python3
"""Standalone Nix2office navigation prototype with fictional data."""

import curses
import locale
import os
import sys
import textwrap
from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    choices: tuple[str, ...]
    hint: str = ""
    required: bool = False


@dataclass(frozen=True)
class Page:
    title: str
    fields: tuple[Field, ...]


DISK = Field("disk", "Целеви диск", ("SSD 120 GiB", "SSD 240 GiB"), required=True)
ACCOUNT = Field("account", "Локален потребител", ("office-demo", "training-demo"), required=True)
ACCESS = Field("access", "Администраторски достъп", ("Само локален", "SSH с примерен публичен ключ"), required=True)
RDP = Field("rdp", "Отдалечени връзки", ("Счетоводство · rdp.example.test", "Счетоводство и Склад · 2 RDP профила"), required=True)
CATALOG = Field("packages", "Каталог", ())
YES_NO = ("Да", "Не")
MACHINE = Page("Компютър и диск", (DISK,))
USERS = Page("Потребители и достъп", (ACCOUNT, ACCESS,
    Field("support", "RustDesk поддръжка", ("Изключена", "С потвърждение"))))
HARDWARE = Page("Хардуер и оптимизации", (
    Field("bluetooth", "Bluetooth", ("Автоматично · открит адаптер", "Изключен")),
    Field("video", "Видеодекодиране", ("Автоматично · Intel VA-API", "Софтуерно")),
    Field("memory", "Памет", ("Автоматично · профил Light", "Стандартен профил")),
))
DESKTOP = Page("Работна среда", (
    Field("keyboard", "Клавиатура", ("US + BG фонетична", "US + BG БДС")),
    Field("splash", "Графично зареждане", YES_NO),
))
APPLICATIONS = Page("Приложения", (
    Field("browser", "Браузър", ("Firefox ESR", "Brave", "Chromium"),
          "Firefox ESR е предложен с настройки за 2 GiB RAM."),
    Field("office", "Офис пакет", ("LibreOffice", "ArtCraft", "ONLYOFFICE")),
    Field("pdf", "PDF инструменти", ("PDF Arranger", "PDF Arranger + Xournal++", "Само четец")),
    Field("fonts", "Офис съвместими шрифтове", ("Carlito + Caladea", "Carlito + Caladea + Microsoft Core Fonts")),
    CATALOG,
))
FILES = Page("Файлове и мрежа", (
    Field("sync", "Синхронизация", ("Nextcloud", "DriveCraft", "Изключена"),
          "Акаунтът се настройва от потребителя след вход."),
    Field("sharing", "Windows споделяне", ("Само достъп до чужди папки", "Достъп + споделена папка", "Изключено")),
))
UPDATE = Page("Обновяване", (
    Field("revision", "Системна ревизия", ("Текуща · NixOS 26.11", "Нова · NixOS 26.11 (демо)")),
))
PACKAGES = (
    ("Remmina", "мрежа rdp vnc отдалечен"),
    ("VLC", "видео звук медия player"),
    ("GIMP", "снимка изображения graphics"),
    ("Mousepad", "текст редактор editor"),
    ("Qalculate!", "калкулатор calculator"),
)


class Scenario:
    def __init__(self, mode, role):
        self.mode = mode
        self.pages = [MACHINE, USERS] if mode == "install" else []
        self.pages.append(DESKTOP)
        if role != "Thin":
            self.pages.extend((APPLICATIONS, FILES))
        if role != "Office":
            fields = [
                RDP,
                Field("usb", "USB дискове през RDP", YES_NO if role == "Thin" else ("Не", "Да")),
            ]
            if role == "Thin":
                fields.append(Field("startup", "При вход", ("Меню „Връзки“", "Автоматично · Счетоводство")))
            self.pages.append(Page("Отдалечена работа", tuple(fields)))
        self.pages.append(HARDWARE)
        if mode == "maintain":
            self.pages.append(UPDATE)
        self.values = {}
        for page in self.pages:
            for field in page.fields:
                if field is CATALOG:
                    value = ("VLC",) if mode == "maintain" else ()
                elif mode == "install" and field.required:
                    value = ""
                else:
                    value = field.choices[0]
                self.values[field.key] = value
        self.original = self.values.copy()

    def missing(self, pages):
        return [
            field.label for page in pages for field in page.fields
            if field.required and not self.values[field.key]
        ]

    def review(self):
        entries = []
        for page in self.pages:
            for field in page.fields:
                value = self.values[field.key]
                if self.mode == "install":
                    entries.append(f"{field.label}  ·  {display(value)}")
                elif field is CATALOG:
                    old = set(self.original[field.key])
                    new = set(value)
                    entries.extend(f"+ {name}" for name in sorted(new - old))
                    entries.extend(f"− {name}" for name in sorted(old - new))
                elif value != self.original[field.key]:
                    entries.append(f"{field.label}  ·  {self.original[field.key]} → {value}")
        return entries or ["Няма чакащи промени."]


def display(value):
    if isinstance(value, tuple):
        return ", ".join(value) or "Няма избрани"
    return value or "Задължителен избор"


NEXT = (curses.KEY_F10, curses.KEY_RIGHT)
BACK = (chr(27), curses.KEY_LEFT)
ENTER = ("\n", "\r", curses.KEY_ENTER)


class Terminal:
    def __init__(self, window):
        self.window = window
        curses.set_escdelay(40)
        if curses.has_colors():
            curses.start_color()
            curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_BLUE)
            self.accent = curses.color_pair(1) | curses.A_BOLD
        else:
            self.accent = curses.A_REVERSE | curses.A_BOLD
        try:
            curses.curs_set(0)
        except curses.error:
            pass

    def draw(self, title, rows, cursor=None, *, side=(), overview=False, note="", keys="Esc Назад"):
        height, width = self.window.getmaxyx()
        self.window.erase()

        def line(y, x, value, limit, style=0):
            if 0 <= y < height and limit > 0:
                self.window.addnstr(y, x, value, limit, style)

        line(0, 0, " Nix2office  ·  ДЕМО ".ljust(width - 1), width - 1, self.accent)
        line(2, 1, title, width - 2, curses.A_BOLD)
        body_height = max(1, height - 7)
        split = bool(side) and width >= 76
        # A compact column uses separate screens. Wide terminals can show the
        # section list alongside the summary or the current editor.
        left_width = min(34, width // 2) if split else 0
        def pane(items, active, x, limit):
            start = max(0, (active or 0) - body_height + 1)
            for offset, value in enumerate(items[start:start + body_height]):
                focused = start + offset == active
                prefix = "› " if focused else "  "
                line(4 + offset, x, (prefix + value).ljust(max(0, limit)), limit,
                     self.accent if focused else 0)
            if len(items) > body_height:
                return f"{start + 1}–{min(start + body_height, len(items))} от {len(items)}"
            return ""

        if split and overview:
            position = pane(rows, cursor, 1, left_width - 2)
            pane(side, None, left_width + 1, width - left_width - 3)
        else:
            if split:
                pane(side, None, 1, left_width - 2)
            position = pane(rows, cursor, left_width + 1, width - left_width - 3)
        line(height - 3, 1, note or position, width - 2, curses.A_BOLD)
        line(height - 1, 0, (" " + keys).ljust(width - 1), width - 1, curses.A_REVERSE)
        self.window.refresh()

    def choose(self, title, rows, index=0, note=""):
        while True:
            self.draw(title, rows, index, note=note, keys="↑↓ Избор   Enter Потвърди   Esc Назад")
            key = self.window.get_wch()
            if key in BACK or key == "q":
                return None
            if key in ENTER:
                return index
            index = move(key, index, len(rows))

    def catalog(self, selected):
        selected = set(selected)
        query = ""
        index = 0
        while True:
            matches = [
                name for name, terms in PACKAGES
                if all(word in f"{name} {terms}".casefold() for word in query.casefold().split())
            ]
            index = min(index, max(0, len(matches) - 1))
            rows = [f"[{'✓' if name in selected else ' '}] {name}" for name in matches]
            self.draw(f"Каталог  /  Търсене › {query}",
                      rows or ["Няма съвпадения"], index if rows else None,
                      note="Избрани · " + (", ".join(sorted(selected)) or "няма"),
                      keys="Пиши за търсене   Enter Отметка   F10 Готово   Esc Отказ")
            key = self.window.get_wch()
            if key == chr(27):
                return None
            if key == curses.KEY_F10:
                return tuple(sorted(selected))
            if key in ENTER and matches:
                name = matches[index]
                if name in selected:
                    selected.remove(name)
                else:
                    selected.add(name)
            elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                query = query[:-1]
            elif key == "\x15":
                query = ""
            elif isinstance(key, str) and key.isprintable():
                query += key
            else:
                index = move(key, index, len(matches))

    def form(self, heading, page, scenario, side=()):
        index = 0
        while True:
            fields = page.fields
            field = fields[index]
            rows = [f"{item.label}  ·  {display(scenario.values[item.key])}" for item in fields]
            end = "F10 Готово" if side else "F10 Напред"
            self.draw(f"{heading}  /  {page.title}", rows, index, side=side,
                      note=field.hint, keys=f"↑↓ Поле   Enter Редактирай   {end}   Esc Назад")
            key = self.window.get_wch()
            if key in BACK:
                return False
            if key in NEXT:
                return True
            if key in ENTER:
                value = scenario.values[field.key]
                if field is CATALOG:
                    result = self.catalog(value)
                else:
                    current = field.choices.index(value) if value else 0
                    choice = self.choose(field.label, field.choices, current, field.hint)
                    result = field.choices[choice] if choice is not None else None
                if result is not None:
                    scenario.values[field.key] = result
            index = move(key, index, len(fields))

    def review(self, heading, scenario):
        position = 0
        entries = scenario.review()
        action = "инсталация" if scenario.mode == "install" else "прилагане"
        while True:
            width = self.window.getmaxyx()[1]
            rows = [part for entry in entries for part in textwrap.wrap(entry, max(1, width - 6))]
            position = min(position, len(rows) - 1)
            self.draw(f"{heading}  /  Преглед", rows, position, note="Демонстрационни данни",
                      keys=f"↑↓ Преглед   F10 Симулирай {action}   Esc Назад")
            key = self.window.get_wch()
            if key in BACK:
                return False
            if key == curses.KEY_F10:
                result = self.choose("Симулация", ("Върни се към прегледа", f"Симулирай {action}"))
                if result == 1:
                    self.choose("Симулацията приключи", ("Към началния избор",),
                                note="Можеш да повториш задачата с другата навигация.")
                    return True
            position = move(key, position, len(rows))


def move(key, index, size):
    if not size:
        return 0
    if key in (curses.KEY_UP, curses.KEY_BTAB):
        return (index - 1) % size
    if key in (curses.KEY_DOWN, "\t"):
        return (index + 1) % size
    return index


def guided(ui, scenario, role):
    index = 0
    while 0 <= index < len(scenario.pages):
        page = scenario.pages[index]
        position = f"A · {role} · Стъпка {index + 1}/{len(scenario.pages) + 1}"
        if ui.form(position, page, scenario):
            missing = scenario.missing((page,))
            if missing:
                ui.choose("Задължителни настройки", missing)
                continue
            index += 1
            if index == len(scenario.pages):
                if ui.review(f"A · {role}", scenario):
                    return
                index -= 1
        else:
            index -= 1


def dashboard(ui, scenario, role):
    index = 0
    pages = scenario.pages
    while True:
        missing = scenario.missing(pages)
        sections = [
            ("! " if scenario.missing((page,)) else "✓ ") + page.title for page in pages
        ] + ["  Преглед"]
        details = (
            tuple("! " + label for label in missing) if missing else ("✓ Готово за преглед",)
        )
        ui.draw(f"B · {role} · Конфигурация", sections, index,
                side=details, overview=True,
                note=f"Задължителни решения · {len(missing)}" if missing else "Готово за преглед",
                keys="↑↓ Секция   Enter Отвори   F10 Преглед   Esc Към начален екран")
        key = ui.window.get_wch()
        if key in BACK:
            return
        review_requested = key == curses.KEY_F10 or (key in ENTER and index == len(pages))
        if review_requested:
            if missing:
                ui.choose("Задължителни настройки", missing)
                index = next(i for i, page in enumerate(pages) if scenario.missing((page,)))
            elif ui.review(f"B · {role}", scenario):
                return
        elif key in ENTER:
            side = [("› " if i == index else "  ") + page.title for i, page in enumerate(pages)]
            ui.form(f"B · {role}", pages[index], scenario, side)
        else:
            index = move(key, index, len(sections))


def run(window):
    ui = Terminal(window)
    modes = (
        ("A · Инсталация · последователни стъпки", "install", guided),
        ("B · Инсталация · пряк избор на секция", "install", dashboard),
        ("A · Поддръжка · последователни стъпки", "maintain", guided),
        ("B · Поддръжка · пряк избор на секция", "maintain", dashboard),
    )
    index = 0
    while True:
        choice = ui.choose("Сравни две навигации", [label for label, _, _ in modes], index,
                           "Демо машина · Intel Bay Trail · 2 GiB RAM · UEFI")
        if choice is None:
            return
        index = choice
        _, mode, navigate = modes[choice]
        if mode == "install":
            roles = ("Office", "Hybrid", "Thin")
            selected = ui.choose("Предназначение на машината", (
                "Office · локални приложения", "Hybrid · офис и отдалечена работа",
                "Thin · минимален киоск",
            ), 1, note="Предложение според хардуера · Light")
            if selected is None:
                continue
            role = roles[selected]
        else:
            role = "Hybrid"
        navigate(ui, Scenario(mode, role), role)


if __name__ == "__main__":
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.environ.get("TERM") in ("dumb", None):
        sys.exit("Отвори прототипа в интерактивен терминал с UTF-8.")
    locale.setlocale(locale.LC_ALL, "")
    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass
