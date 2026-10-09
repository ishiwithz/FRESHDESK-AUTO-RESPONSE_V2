"""Test masker: replaces e-mail addresses with numbered placeholders."""

import re

from kb_core.masking import MaskedText, issue_masked_text

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


class FakeMasker:
    def __init__(self) -> None:
        self.inputs: list[str] = []

    def mask(self, text: str) -> MaskedText:
        self.inputs.append(text)
        seen: dict[str, str] = {}

        def repl(match: re.Match[str]) -> str:
            addr = match.group(0)
            if addr not in seen:
                seen[addr] = f"<EMAIL_{len(seen) + 1}>"
            return seen[addr]

        return issue_masked_text(_EMAIL.sub(repl, text))
