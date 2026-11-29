"""The canonical text form of a principal identity."""

import re

_PRINCIPAL = re.compile(r"[a-z0-9][a-z0-9:_.-]{0,63}")


def is_valid_principal(value: object) -> bool:
    return (type(value) is str and _PRINCIPAL.fullmatch(value) is not None
            and not value.endswith(":"))


def is_human(principal: str) -> bool:
    return is_valid_principal(principal) and principal.startswith("human:")
