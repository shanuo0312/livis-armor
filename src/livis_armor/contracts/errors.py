class ArmorError(Exception):
    """Base exception for stable, user-facing failures."""


class ValidationError(ArmorError):
    pass


class StateTransitionError(ArmorError):
    pass


class ConcurrencyError(ArmorError):
    pass


class RunnerError(ArmorError):
    pass


class RunnerProtocolError(RunnerError):
    pass


class RunnerTimeout(RunnerError):
    pass


class NotFoundError(ArmorError):
    pass


class ConflictError(ArmorError):
    pass


class WebhookSignatureError(ArmorError):
    pass
