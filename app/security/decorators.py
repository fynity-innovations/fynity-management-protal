from __future__ import annotations

from functools import wraps

from flask import abort
from flask_login import current_user


def require_admin():
    """Blueprint-level hook: bp.before_request(require_admin). All three founders pass equally."""
    if not current_user.is_authenticated or current_user.role != "admin":
        abort(403)


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        require_admin()
        return view(*args, **kwargs)
    return wrapper
