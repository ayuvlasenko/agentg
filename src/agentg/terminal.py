import signal
from collections.abc import Iterator
from contextlib import contextmanager

import click


def ask(question: str, hide_input: bool = False, value_type: click.ParamType | None = None):
    with _interruptible():
        return click.prompt(question, hide_input=hide_input, type=value_type, err=True)


@contextmanager
def _interruptible() -> Iterator[None]:
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
