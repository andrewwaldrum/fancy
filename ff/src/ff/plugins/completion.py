"""`ff completion SHELL`: the shell completion script. The script calls
`ff __complete -- WORDS...` (see ff.host.complete)."""

from __future__ import annotations

from pathlib import Path

from ff.plugin import Command, Context, Result

SHELL_DIR = Path(__file__).parent.parent / "shell"
SHELLS = ("bash", "zsh")


def script(shell: str) -> str:
    """The completion script for a shell (for ff and ii)."""
    return (SHELL_DIR / f"ff.{shell}").read_text()


def run_completion(ctx: Context) -> Result:
    return {"shell": ctx.args.shell, "script": script(ctx.args.shell)}


COMMANDS = [
    Command(
        "completion",
        'print a shell completion script: eval "$(ff completion zsh)"',
        run_completion,
        lambda p: p.add_argument("shell", choices=SHELLS),
        human_lines=lambda r: r["script"].splitlines(),
        needs_repo=False,
    ),
]
