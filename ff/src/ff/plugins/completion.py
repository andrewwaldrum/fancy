"""`ff completion SHELL`: the shell completion script (see ff.complete)."""

from __future__ import annotations

from ff.complete import SHELLS, script
from ff.plugin import Command, Context, Result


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
