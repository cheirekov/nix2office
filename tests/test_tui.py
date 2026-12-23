"""Exercise the shared dashboard with real key bindings and terminal layout."""
from io import BufferedReader, BytesIO, StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import questionary
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from nix2office.tui import INSTALL_PROGRESS_PREFIX, OperationScreen, Section, TerminalMenus, choose_section, copy_with_progress, dashboard_session


class DashboardTests(unittest.TestCase):
    def test_dashboard_keeps_alternate_screen_through_operation_and_result(self):
        screen = StringIO()
        terminal = Vt100_Output(screen, lambda: Size(15, 62), term="xterm")
        with create_pipe_input() as keys, create_app_session(input=keys, output=terminal), dashboard_session():
            menus = TerminalMenus(questionary, "Поддръжка")
            keys.send_text("\r")
            self.assertEqual(choose_section("Поддръжка", "", [Section("review", "Преглед")]), "review")
            with menus.operation("Локален build") as operation:
                operation.status("Изграждане на системата")
            with menus.operation("Прилагане") as operation:
                operation.status("Проверка на SSH")
            self.assertNotIn("\x1b[?1049l", screen.getvalue())
            keys.send_text("\r")
            menus.result("Резултат", "Трансфер: 0 B")
        rendered = screen.getvalue()
        self.assertEqual(rendered.count("\x1b[?1049h"), 1)
        self.assertEqual(rendered.count("\x1b[?1049l"), 1)
        self.assertIn("Трансфер: 0 B", rendered)

    def test_progress_preserves_transferred_data(self):
        source = b"example payload\x00" * 32768
        target = BytesIO()
        messages = []
        count = copy_with_progress(BufferedReader(BytesIO(source)), target, messages.append, interval=0)
        self.assertEqual(count, len(source))
        self.assertEqual(target.getvalue(), source)
        self.assertIn("MiB/s", messages[-1])

    def test_subprocess_progress_updates_status_inside_dashboard(self):
        screen = StringIO()
        terminal = Vt100_Output(screen, lambda: Size(15, 80), term="xterm")
        status = "Прехвърляне към SSD · 26.1 MiB · 7.3 MiB/s"
        line = INSTALL_PROGRESS_PREFIX + "stage\t" + status
        with create_pipe_input() as keys, create_app_session(input=keys, output=terminal), dashboard_session():
            menus = TerminalMenus(questionary, "Първа инсталация")
            with menus.operation("Инсталиране") as operation:
                def progress(message):
                    if message == line:
                        operation.status(status)
                        return True
                    return False
                operation.run([sys.executable, "-c", f"print({line!r}); print('nixos-install output')"],
                              on_line=progress)
        self.assertIn(status, screen.getvalue())
        self.assertNotIn(INSTALL_PROGRESS_PREFIX, screen.getvalue())
        self.assertIn("nixos-install output", menus.details)
        self.assertEqual(screen.getvalue().count("\x1b[?1049h"), 1)
        self.assertEqual(screen.getvalue().count("\x1b[?1049l"), 1)

    def test_transfer_status_wraps_at_console_size(self):
        terminal = DummyOutput()
        screen = StringIO()
        with patch.object(terminal, "get_size", return_value=Size(8, 44)), \
                patch.object(terminal, "write", side_effect=screen.write):
            progress = OperationScreen(terminal, "Поддръжка")
            progress.status("Прехвърляне на 42 липсващи store paths · изпратени 26.1 MiB · 7.3 MiB/s")
        self.assertIn("26.1 MiB", screen.getvalue())
        self.assertIn("7.3 MiB/s", screen.getvalue())

    def test_f10_opens_review_directly(self):
        with create_pipe_input() as keys:
            keys.send_text("\x1b[21~")
            terminal = DummyOutput()
            with patch("prompt_toolkit.output.create_output", return_value=terminal), \
                    create_app_session(input=keys, output=terminal):
                result = choose_section("Поддръжка", "Hybrid", [
                    Section("programs", "Приложения"), Section("review", "Преглед"),
                ])
        self.assertEqual(result, "review")

    def test_dashboard_renders_and_opens_selected_section_at_different_sizes(self):
        sections = [
            Section("programs", "Програми", "DriveCraft"),
            Section("fonts", "Шрифтове", "Carlito/Caladea"),
            Section("review", "Преглед и build", "Потвърди локалния build"),
        ]
        for rows, columns in ((55, 240), (25, 120), (25, 80), (15, 62), (8, 44)):
            with self.subTest(rows=rows, columns=columns), create_pipe_input() as keys:
                terminal = DummyOutput()
                screen = StringIO()
                keys.send_text("\t\r\x03")
                with patch.object(terminal, "get_size", return_value=Size(rows, columns)), \
                     patch.object(terminal, "write", side_effect=screen.write), \
                     patch("prompt_toolkit.output.create_output", return_value=terminal), \
                     create_app_session(input=keys, output=terminal):
                    result = choose_section("Поддръжка", "Hybrid", sections, default="fonts")
                self.assertEqual(result, "review")
                self.assertIn("Nix2office", screen.getvalue())
                self.assertIn("Esc Назад", screen.getvalue())

    def test_edit_and_review_stay_in_full_screen_at_console_size(self):
        terminal = DummyOutput()
        screen = StringIO()
        menus = TerminalMenus(questionary, "Поддръжка")
        menus.section = "Преглед"
        menus.details = "Добавяне: btop\nПроверка на конфигурацията"
        with create_pipe_input() as keys, \
                patch.object(terminal, "get_size", return_value=Size(25, 80)), \
                patch.object(terminal, "write", side_effect=screen.write), \
                create_app_session(input=keys, output=terminal):
            keys.send_text("\x1b[6~y")
            question = menus.confirm("Потвърди build?", default=False)
            self.assertTrue(question.application.full_screen)
            self.assertTrue(question.ask())
            keys.send_text("\x1b")
            self.assertIsNone(menus.text("Име на машина:").ask())
        self.assertIn("Добавяне: btop", screen.getvalue())
        self.assertIn("Esc Назад", screen.getvalue())
