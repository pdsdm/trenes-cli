class TrenesError(Exception):
    exit_code = 1
    kind = "internal"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def to_dict(self) -> dict:
        return {"type": self.kind, "message": self.message, "exit_code": self.exit_code}


class UsageError(TrenesError):
    exit_code = 2
    kind = "usage"


class BlockedError(TrenesError):
    exit_code = 5
    kind = "blocked"


class UpstreamError(TrenesError):
    exit_code = 5
    kind = "upstream_unavailable"


class ApiChangedError(TrenesError):
    exit_code = 7
    kind = "api_changed"
