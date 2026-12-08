"""Explicit application session and a cleanup-only resource."""

from contextlib import contextmanager
from rtnq import App

app = App("Lifecycle demo")


@app.resource("messages")
@contextmanager
def messages(app):
    buffer = []
    print("RESOURCE OPEN")
    try:
        yield buffer
    finally:
        print("RESOURCE CLOSED")


@app.on_start
def start(app):
    print("START:", app.lifecycle_state)


@app.on_stop
def stop(app):
    print("STOP:", app.lifecycle_state)
    assert app.get_resource("messages") == ["hello"]


def main(app):
    app.get_resource("messages").append("hello")
    print("RUN:", app.lifecycle_state)


if __name__ == "__main__":
    app.launch(main)
    print("FINAL:", app.lifecycle_state)
