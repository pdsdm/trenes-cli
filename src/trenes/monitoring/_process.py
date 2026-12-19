import subprocess


def run(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    data = None if stdin is None else stdin.encode("utf-8", "surrogateescape")
    try:
        done = subprocess.run(args, input=data, capture_output=True, timeout=30)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 127, "", str(error))
    return subprocess.CompletedProcess(args, done.returncode, done.stdout.decode("utf-8", "surrogateescape"),
                                       done.stderr.decode("utf-8", "replace"))
