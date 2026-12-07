"""Gas and CO wording. A match must never reach a booking tool."""

import re
from collections.abc import Iterable


def words(text: str) -> str:
    """Lowercase words with one space around each, so terms match on word boundaries."""
    joined = re.sub(r"\b([^\W\d_])\.(?=[^\W\d_]\b)", r"\1", text.casefold())  # C.O. -> co.
    found = re.findall(r"[^\W_]+", joined)
    return f" {' '.join(found)} "


def find_hazard(text: str, terms: Iterable[str]) -> str | None:
    """The first term found in the text, also with a common ending ("gas leaked")."""
    haystack = words(text)
    for term in terms:
        if re.search(re.escape(words(term).rstrip()) + r"(?:s|ed|ing|age)? ", haystack):
            return term
    return None
