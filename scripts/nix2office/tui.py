"""Terminal screens shared by configuration, installation and maintenance."""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import re
import subprocess
from textwrap import wrap
from time import monotonic


SCREEN_STYLE = {
    "screen": "bg:#142337 #e4ecf7",
    "heading": "bold reverse",
    "help": "reverse",
    "detail-title": "bold",
}
ANSI_SEQUENCE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
INSTALL_PROGRESS_PREFIX = "nix2office-install\t"


def plain_output(text):
    return "".join(c for c in ANSI_SEQUENCE.sub("", text) if c.isprintable() or c in "\n\t")


def transfer_size(size):
    if size < 1024:
        return f"{size} B"
    if size < 2**20:
        return f"{size / 1024:.1f} KiB"
    return f"{size / 2**20:.1f} MiB"


def copy_with_progress(source, target, report, *, interval):
    """Report compressed bytes written to the transport, with no total-size estimate."""
    started = last_report = monotonic()
    sent = 0
    while chunk := source.read1(128 * 1024):
        target.write(chunk)
        sent += len(chunk)
        now = monotonic()
        if now - last_report >= interval:
            elapsed = now - started
            mib = sent / 2**20
            report(f"Изпратени {transfer_size(sent)} · {mib / elapsed:.1f} MiB/s · {elapsed:.0f} s")
            last_report = now
    return sent


class DashboardOutput:
    """Give each renderer a fresh frame inside one dashboard terminal buffer."""

    def __init__(self, output):
        self.output = output

    def __getattr__(self, name):
        return getattr(self.output, name)

    def enter_alternate_screen(self):
        self.output.cursor_goto(1, 1)
        self.output.erase_down()

    def quit_alternate_screen(self):
        # Only the owning dashboard session restores the original terminal.
        pass


@contextmanager
def dashboard_session():
    from prompt_toolkit.application import create_app_session, get_app_session

    output = get_app_session().output
    with create_app_session(output=DashboardOutput(output)):
        output.enter_alternate_screen()
        try:
            yield
        finally:
            output.reset_attributes()
            output.show_cursor()
            output.quit_alternate_screen()
            output.flush()


class TerminalMenus:
    """Keep the existing field validation inside the terminal interface."""

    def __init__(self, questions, title):
        self.questions = questions
        self.title = title
        self.section = ""
        self.details = ""

    @property
    def Choice(self):
        return self.questions.Choice

    def notice(self, message):
        self.details = message

    def _field(self, kind, *args, **kwargs):
        question = getattr(self.questions, kind)(*args, **kwargs)
        from prompt_toolkit.application import Application

        app = getattr(question, "application", None)
        if not isinstance(app, Application):
            return question

        from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
        from prompt_toolkit.layout import HSplit, Window
        from prompt_toolkit.layout.controls import FormattedTextControl
        from prompt_toolkit.styles import Style, merge_styles
        from prompt_toolkit.widgets import TextArea

        heading = " · ".join(filter(None, ("Nix2office", self.title, self.section)))
        help_text = "Enter Потвърди  Esc Назад" if self.section else "Enter Потвърди  Esc Отказ"
        if kind == "checkbox":
            help_text = "Space Отметни  " + help_text
        panes = [Window(FormattedTextControl(heading), height=1, style="class:heading")]
        keys = KeyBindings()

        @keys.add("escape", eager=True)
        def cancel(event):
            event.app.exit(result=None)

        if self.details:
            report = TextArea(text=self.details, read_only=True, scrollbar=True,
                              wrap_lines=True, focusable=False)
            panes.append(report)
            help_text += "  PgUp/PgDn Преглед"

            @keys.add("pageup", eager=True)
            @keys.add("pagedown", eager=True)
            def scroll(event):
                lines = max(1, event.app.output.get_size().rows - 6)
                if event.key_sequence[-1].key == "pageup":
                    report.buffer.cursor_up(count=lines)
                else:
                    report.buffer.cursor_down(count=lines)

        panes.extend([app.layout.container,
                      Window(FormattedTextControl(help_text), height=1, style="class:help")])
        app.layout.container = HSplit(panes, style="class:screen")
        app.key_bindings = merge_key_bindings([app.key_bindings, keys]) if app.key_bindings else keys
        app.style = merge_styles([app.style, Style.from_dict(SCREEN_STYLE)])
        app.full_screen = True
        app.renderer.full_screen = True
        return question

    def text(self, *args, **kwargs):
        return self._field("text", *args, **kwargs)

    def select(self, *args, **kwargs):
        return self._field("select", *args, **kwargs)

    def checkbox(self, *args, **kwargs):
        return self._field("checkbox", *args, **kwargs)

    def confirm(self, *args, **kwargs):
        return self._field("confirm", *args, **kwargs)

    def password(self, *args, **kwargs):
        return self._field("password", *args, **kwargs)

    def result(self, title, details):
        self.section = title
        self.details = details
        self.select("Резултат", choices=["Затвори"]).ask()

    @contextmanager
    def operation(self, title):
        from prompt_toolkit.application import get_app_session

        output = get_app_session().output
        screen = OperationScreen(output, f"Nix2office · {self.title} · {title}")
        output.enter_alternate_screen()
        output.hide_cursor()
        try:
            screen.status(title)
            yield screen
        finally:
            self.details = "\n".join(filter(None, (screen.message, *screen.lines)))
            output.show_cursor()
            output.quit_alternate_screen()
            output.flush()


class OperationScreen:
    """Show bounded command output while a synchronous operation owns the terminal."""

    def __init__(self, output, heading):
        self.output = output
        self.heading = heading
        self.message = ""
        self.lines = deque(maxlen=50)
        self.last_draw = 0.0

    def draw(self, *, force=False):
        now = monotonic()
        if not force and now - self.last_draw < 0.15:
            return
        self.last_draw = now
        size = self.output.get_size()
        width = max(1, size.columns - 1)
        status = [line for part in self.message.splitlines() for line in wrap(plain_output(part), width=width)]
        remaining = max(0, size.rows - len(status) - 1)
        tail = list(self.lines)[-remaining:] if remaining else []
        self.output.cursor_goto(1, 1)
        self.output.erase_down()
        for index, line in enumerate([self.heading, *status, *tail][:size.rows], start=1):
            self.output.cursor_goto(index, 1)
            self.output.write(plain_output(line)[:width])
        self.output.flush()

    def status(self, message):
        self.message = message
        self.draw(force=True)

    def run(self, command, *, on_line=None, **kwargs):
        if kwargs.get("capture_output"):
            if "input" not in kwargs:
                kwargs.setdefault("stdin", subprocess.DEVNULL)
            result = subprocess.run(command, **kwargs)
            if result.returncode:
                self.lines.extend(plain_output(result.stderr or "").splitlines()[-50:])
                result.check_returncode()
            return result
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, errors="replace", stdin=subprocess.DEVNULL) as process:
            try:
                for line in process.stdout:
                    line = plain_output(line.rstrip())
                    if on_line is None or not on_line(line):
                        self.lines.append(line)
                        self.draw()
                code = process.wait()
            except BaseException:
                process.terminate()
                raise
        if code:
            raise subprocess.CalledProcessError(code, command)


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    detail: str = ""


def choose_section(title, subtitle, entries, *, default=None, shortcut=None):
    """Return a section key, or None when the operator closes the dashboard."""
    from prompt_toolkit.application import Application, get_app_session
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.containers import DynamicContainer, HSplit, VSplit
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.layout.dimension import Dimension
    from prompt_toolkit.output import ColorDepth
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import RadioList

    label_width = max(len(entry.label) for entry in entries)
    choices = [(entry.key, entry.label.ljust(label_width + 1)) for entry in entries]
    selection = RadioList(choices, default=default, open_character="", close_character="",
                          select_character=" ", show_cursor=False, show_scrollbar=True)
    output = get_app_session().output
    bindings = KeyBindings()

    # RadioList handles Enter itself; the dashboard opens the selected section.
    @selection.control.key_bindings.add("enter")
    def open_section(event):
        selection._handle_enter()
        event.app.exit(result=selection.current_value)

    @bindings.add("tab", eager=True)
    def next_section(event):
        selection._selected_index = (selection._selected_index + 1) % len(entries)

    @bindings.add("s-tab", eager=True)
    def previous_section(event):
        selection._selected_index = (selection._selected_index - 1) % len(entries)

    if shortcut is None and any(entry.key == "review" for entry in entries):
        shortcut = ("review", "Преглед")
    if shortcut:
        @bindings.add("f10", eager=True)
        def open_shortcut(event):
            event.app.exit(result=shortcut[0])

    @bindings.add("escape", eager=True)
    @bindings.add("c-c", eager=True)
    def close(event):
        event.app.exit(result=None)

    def label(value, style, *, height=None, fill=False):
        return Window(FormattedTextControl(value), style=style, height=height,
                      wrap_lines=True, dont_extend_height=not fill)

    def detail(show_title=False):
        entry = entries[selection._selected_index]
        if show_title:
            return FormattedText([("class:detail-title", entry.label), ("", "\n" + entry.detail)])
        return entry.detail

    wide_body = VSplit([
        HSplit([selection, Window()], width=lambda: max(label_width + 4, output.get_size().columns // 3)),
        Window(char="│", width=1, style="class:subtitle"),
        label(lambda: detail(show_title=True), "class:detail", fill=True),
    ], padding=1)
    narrow_body = HSplit([selection, label(detail, "class:detail", height=Dimension(max=3)), Window()])

    def body():
        size = output.get_size()
        if size.columns >= 76:
            return wide_body
        if size.rows >= 10:
            return narrow_body
        return HSplit([selection, Window()])

    layout = Layout(HSplit([
        label(f"Nix2office  ·  {title}", "class:heading"),
        label(subtitle, "class:subtitle", height=Dimension(max=3)),
        Window(height=lambda: int(output.get_size().rows >= 16)),
        DynamicContainer(body),
        label("↑↓/Tab Избор  Enter Отвори  Esc Назад"
              + (f"  F10 {shortcut[1]}" if shortcut else ""), "class:help"),
    ], style="class:screen"), focused_element=selection)
    active_style = "bold reverse"
    if output.get_default_color_depth() != ColorDepth.DEPTH_1_BIT:
        active_style = "bold bg:#afd4f5 #142337"
    application = Application(
        layout=layout, key_bindings=bindings, output=output, full_screen=True,
        style=Style.from_dict({
            **SCREEN_STYLE,
            "subtitle": "#b0c7df",
            "detail": "#e4ecf7",
            "radio-selected": active_style,
            "scrollbar.arrow": "bg:#173753 #b0c7df",
            "scrollbar.background": "bg:#142337",
            "scrollbar.button": "bg:#607e9a",
        }),
    )
    try:
        return application.run()
    except EOFError:
        return None
