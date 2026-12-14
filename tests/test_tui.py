"""Exercise the shared dashboard with real key bindings and terminal layout."""
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import questionary
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from nix2office.tui import Section, TerminalMenus, choose_section


class DashboardTests(unittest.TestCase):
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
