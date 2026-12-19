import html
import sys

from . import _process

NOTIFY_SCRIPT = ("on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run")


def notify(title: str, body: str) -> bool:
    title, body = title.replace("\0", ""), body.replace("\0", "")
    if sys.platform == "darwin":
        script = [part for line in NOTIFY_SCRIPT for part in ("-e", line)]
        return _process.run(["osascript", *script, "--", title, body]).returncode == 0
    if sys.platform.startswith("linux"):
        args = ["notify-send", "--app-name=trenes", "--", title, html.escape(body, quote=False)]
        return _process.run(args).returncode == 0
    return False
