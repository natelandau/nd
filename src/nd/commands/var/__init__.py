"""The ``nd var`` command: list, read, set, push, and delete Nomad variables."""

import typer

from nd.commands.var import command, sync

app = typer.Typer(
    help="Compare Nomad variables with spec files, and read, set, push, and delete them.",
    no_args_is_help=True,
)
app.command(name="list")(command.list_)
app.command(name="get")(command.get)
app.command(name="set")(command.set_)
app.command(name="unset")(command.unset)
app.command(name="delete")(sync.delete)
app.command(name="push")(sync.push)

__all__ = ["app"]
