from typing import Never


def fail_before_yield(error: Exception) -> Never:
    raise error
