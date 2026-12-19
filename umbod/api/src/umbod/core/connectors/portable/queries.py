from typing import cast

from umbod.core.persistence import Equals, Field
from umbod.proxies import Model


def matches_text[Row: Model](key: Field[Row, str], value: str) -> Equals[Row, object]:
    return cast(Equals[Row, object], Equals(key, value))
