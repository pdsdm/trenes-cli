from typing import Any, Protocol


class Operator(Protocol):
    name: str
    needs_browser: bool

    def search(self, *args: Any, **kwargs: Any) -> Any: ...

    def link(self, *args: Any, **kwargs: Any) -> Any: ...
