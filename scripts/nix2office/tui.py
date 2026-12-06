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
    from prompt_toolkit.layout.containers import DynamicContainer, HorizontalAlign, HSplit, VerticalAlign, VSplit
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.layout.dimension import Dimension
    from prompt_toolkit.output import ColorDepth, create_output
    from prompt_toolkit.styles import Style
    from prompt_toolkit.widgets import Box, RadioList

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
        HSplit([selection], width=label_width + 6),
        label(lambda: detail(show_title=True), "class:detail", fill=True),
    ], padding=2)
    narrow_body = HSplit([selection, label(detail, "class:detail", height=Dimension(max=3))])

    def body():
        size = output.get_size()
        if size.columns >= 76:
            return wide_body
        if size.rows >= 10:
            return narrow_body
        return selection

    card = HSplit([
        label(f"Nix2office  ·  {title}", "class:heading"),
        label(subtitle, "class:subtitle", height=Dimension(max=3)),
        Window(height=lambda: int(output.get_size().rows >= 16)),
        DynamicContainer(body),
        label("↑↓/Tab Избор  Enter Отвори  Esc Изход", "class:help"),
    ])
    centered_card = HSplit([
        VSplit([Box(card, padding_left=2, padding_right=2, padding_top=1, padding_bottom=1,
                    width=Dimension(preferred=96, max=96), style="class:panel")],
               align=HorizontalAlign.CENTER),
    ], align=VerticalAlign.CENTER)
    compact_card = Box(card, padding_left=1, padding_right=1, padding_top=0, padding_bottom=0,
                       style="class:panel")

    def dashboard():
        size = output.get_size()
        return centered_card if size.columns >= 76 and size.rows >= 16 else compact_card

    layout = Layout(HSplit([DynamicContainer(dashboard)], style="class:screen"),
                    focused_element=selection)
    active_style = "bold reverse"
    if output.get_default_color_depth() != ColorDepth.DEPTH_1_BIT:
        active_style = "bold bg:#afd4f5 #142337"
    application = Application(
        layout=layout, key_bindings=bindings, output=output, full_screen=True,
        style=Style.from_dict({
            "screen": "bg:#142337 #e4ecf7",
            "panel": "bg:#173753",
            "heading": "bold #d6e8ff",
            "subtitle": "#b0c7df",
            "detail-title": "bold #d6e8ff",
            "detail": "#e4ecf7",
            "help": "bold #b0c7df",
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
