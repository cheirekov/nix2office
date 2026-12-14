"""Terminal screens shared by configuration, installation and maintenance."""
from dataclasses import dataclass


SCREEN_STYLE = {
    "screen": "bg:#142337 #e4ecf7",
    "heading": "bold reverse",
    "help": "reverse",
    "detail-title": "bold",
}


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


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    detail: str = ""


def choose_section(title, subtitle, entries, *, default=None, shortcut=None):
    """Return a section key, or None when the operator closes the dashboard."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.containers import DynamicContainer, HSplit, VSplit
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.layout.dimension import Dimension
    from prompt_toolkit.output import ColorDepth, create_output
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import RadioList

    label_width = max(len(entry.label) for entry in entries)
    choices = [(entry.key, entry.label.ljust(label_width + 1)) for entry in entries]
    selection = RadioList(choices, default=default, open_character="", close_character="",
                          select_character=" ", show_cursor=False, show_scrollbar=True)
    output = create_output()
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
