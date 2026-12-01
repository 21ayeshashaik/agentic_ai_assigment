class ToolError(Exception):
    """Base class for tool failures."""

class TransientToolError(ToolError):
    """Worth retrying as-is: timeout, 5xx, rate limit, malformed/flaky response."""

class PermanentToolError(ToolError):
    """Retrying with identical input will not help: bad input, unsupported op, 4xx."""

class NeedsClarification(Exception):
    """The goal is too ambiguous to plan without guessing something material."""
    def __init__(self, question: str):
        super().__init__(question)
        self.question = question
