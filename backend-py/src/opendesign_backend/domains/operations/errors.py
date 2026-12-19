"""operations 错误合同：机器码 Code + 具体 reason。

复用 operations.OperationError（code=机器码，reason=具体原因，http_status 由 reason 映射）。
"""
from ..operations import OperationError

_STATUS = {"invalid_argument": 400, "not_found": 404, "conflict": 409,
           "precondition_failed": 412, "read_only": 403, "unsupported": 403,
           "permission_denied": 403, "internal": 500}


def invalid_arg(reason, message):
    return OperationError("invalid_argument", reason, message)


def not_found(reason, message):
    return OperationError("not_found", reason, message)


def conflict(reason, message, details=None):
    return OperationError("conflict", reason, message, details)


def precondition_failed(reason, message, details=None):
    return OperationError("precondition_failed", reason, message, details)


def unsupported(reason, message):
    return OperationError("unsupported", reason, message)


def permission_denied(reason, message):
    return OperationError("permission_denied", reason, message)


def read_only_error(reason, message):
    return OperationError("read_only", reason, message)


def internal_error(reason, message, details=None):
    return OperationError("internal", reason, message, details)


def as_error(err):
    if err is None:
        return None
    if isinstance(err, OperationError):
        return err
    return OperationError("internal", "operation_failed", str(err))


def http_status(code):
    return _STATUS.get(code, 500)