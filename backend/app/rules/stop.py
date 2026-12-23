"""STOP matcher (CONV-09, R5).

Runs in code before the model and before the takeover switch. The message must
be exactly STOP (case-insensitive, surrounding spaces and trailing . or ! allowed).
Reworded opt-outs ("stop bhejna band karo") are handled by the model's opt_out tool.
"""

import re

_STOP = re.compile(r"\s*stop\s*[.!]*\s*", re.IGNORECASE)


def is_stop(text: str) -> bool:
    return bool(_STOP.fullmatch(text))
