"""Terminal UI (Rich): cited answers and the chat REPL."""

import re

from rich.console import Console, Group
from rich.markdown import Markdown
from rich.text import Text

from fpl_agent.kb.answer import Answer


def _markdown(text: str, style: str = "") -> Markdown:
    # Keep the model's line breaks: Markdown would join single newlines into one paragraph.
    return Markdown(re.sub(r"(?<!\n)\n(?!\n)", "  \n", text), style=style)


class ChatStream:
    """Plain, append-only chat output: one line per status change, the tool steps, then the
    reply as it streams. Nothing is redrawn, so a long reply never leaves copies behind."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self.phase = ""
        self.started = False  # reply text printed
        self.open_line = False  # the last reply text didn't end its line

    def status(self, phase: str) -> None:
        if phase != self.phase:
            self.line(f"{phase}…")
        self.phase = phase

    def line(self, text: str) -> None:
        self.end_text()
        self.console.print(Text(f"  {text}", style="dim"))

    def text(self, chunk: str) -> None:
        if not self.started:
            chunk = chunk.lstrip()
            if not chunk:
                return
            self.started = True
        self.console.file.write(chunk)
        self.console.file.flush()
        self.open_line = not chunk.endswith("\n")

    def end_text(self) -> None:
        if self.open_line:
            self.console.file.write("\n")
            self.open_line = False


def sources_view(ans: Answer) -> Group:
    """The sources an answer cites, listed under it."""
    parts: list = []
    if ans.cited and not ans.direct:
        parts.append(Text("\nSources", style="bold"))
        for n in ans.cited:
            src = ans.hits[n - 1].source
            date = src.published_at.strftime("%d %b %Y") if src.published_at else "undated"
            title = Text(src.title or src.url, style=f"link {src.url}")
            parts.append(Text.assemble(f"  [{n}] ", title, (f" · {date}", "dim")))
    parts.append(Text(""))
    return Group(*parts)
