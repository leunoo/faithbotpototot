from __future__ import annotations

from typing import Any

_owner_id: int = 0
_store: Any = None
_bot: Any = None
_loop: Any = None


def bind(bot: Any, store: Any, owner_id: int) -> None:
    global _bot, _store, _owner_id
    _bot = bot
    _store = store
    _owner_id = owner_id


def bind_loop(loop: Any) -> None:
    global _loop
    _loop = loop


def loop() -> Any:
    return _loop


def bot() -> Any:
    if _bot is None:
        raise RuntimeError("runtime is not bound")
    return _bot


def store() -> Any:
    if _store is None:
        raise RuntimeError("runtime is not bound")
    return _store


def owner_id() -> int:
    return _owner_id
