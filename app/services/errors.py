"""The error the checking steps raise when something goes wrong.

It carries a message written for the operator (shown on the page) and the
HTTP status to send. Anything else that fails is treated as unexpected.
"""


class CheckerError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message = message
        self.status = status
