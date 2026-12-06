"""Section navigation shared by installation and maintenance."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    detail: str = ""


def choose_section(title, subtitle, entries, *, default=None):
    """Return a section key, or None when the operator closes the dashboard."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.containers import DynamicContainer, HSplit, VSplit
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.layout.dimension import Dimension
    from prompt_toolkit.output import create_output
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import RadioList

    choices = [(entry.key, entry.label) for entry in entries]
    selection = RadioList(choices, default=default, open_character="", close_character="",
                          select_character="›", show_scrollbar=True)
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

    @bindings.add("escape", eager=True)
    @bindings.add("c-c", eager=True)
    def close(event):
        event.app.exit(result=None)

    def label(value, style):
        return Window(FormattedTextControl(FormattedText([(style, value)])),
                      wrap_lines=True, dont_extend_height=True)

    details = HSplit([
        label(f" {entry.label}\n   {entry.detail}", "class:detail")
        for entry in entries if entry.detail
    ])
    compact_details = Window(FormattedTextControl(
        lambda: "  " + entries[selection._selected_index].detail
    ), wrap_lines=True, dont_extend_height=True)
    output = create_output()

    def body():
        if output.get_size().columns < 75:
            return HSplit([selection, compact_details], padding=1)
        return VSplit([HSplit([selection], width=Dimension(preferred=29, max=33)),
                       details], padding=2)

    layout = Layout(HSplit([
        label(f"  Nix2office  ·  {title}", "class:heading"),
        label(f"  {subtitle}", "class:detail"),
        Window(height=1),
        DynamicContainer(body),
        label("  ↑ ↓ / Tab  Избор    Enter  Отвори    Esc  Изход", "class:heading"),
    ]), focused_element=selection)
    application = Application(
        layout=layout, key_bindings=bindings, output=output, full_screen=True,
        style=Style.from_dict({
            "heading": "reverse bold",
            "detail": "",
            "radio-selected": "reverse bold",
        }),
    )
    try:
        return application.run()
    except EOFError:
        return None
