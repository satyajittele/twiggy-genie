class AppError(Exception):
    """An expected failure. `code` is stable for programs, `message` is written for people."""

    def __init__(self, code: str, message: str, status: int = 400, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details

    def to_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **self.details}}
