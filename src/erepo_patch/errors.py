"""Expected failures with stable machine-readable codes."""


class PatchError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
