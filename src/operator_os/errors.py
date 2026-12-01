class ProviderError(Exception):
    def __init__(self, message: str, status_code: int = 502, ambiguous: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.ambiguous = ambiguous


class ConfigurationError(ProviderError):
    def __init__(self, message: str):
        super().__init__(message, status_code=503)
