from functools import wraps

from flask import Blueprint, jsonify, redirect, render_template, request, session

from modules.admin import services

admin_bp = Blueprint("admin", __name__)


def _json_response(result, success_status=200):
    """Loại bỏ trường status nội bộ (nếu có) trước khi trả JSON cho client."""
    body = dict(result)
    default_status = success_status if body.get("ok") else 400
    status = body.pop("status", default_status)
    return jsonify(body), status


def _extract_json_dict():
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _verify_session_user():
    """Kiểm tra phiên đăng nhập và đối chiếu lại trạng thái tài khoản trong CSDL."""
    user_id = session.get("user_id")
    if not user_id:
        return None, (jsonify({"ok": False, "error": "Authentication required"}), 401)

    user = services.get_user_by_id(user_id)
    if user is None:
        session.clear()
        return None, (jsonify({"ok": False, "error": "Authentication required"}), 401)
    if not user["is_active"]:
        session.clear()
        return None, (jsonify({"ok": False, "error": "Tài khoản đã bị khóa"}), 403)

    session["username"] = user["username"]
    session["role"] = user["role"]
    return user, None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        _, err_resp = _verify_session_user()
        if err_resp is not None:
            return err_resp
        return view(*args, **kwargs)

    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user, err_resp = _verify_session_user()
            if err_resp is not None:
                return err_resp
            if user["role"] not in roles:
                return jsonify({"ok": False, "error": "Forbidden"}), 403
            return view(*args, **kwargs)

        return wrapped

    return decorator


@admin_bp.route("/login", methods=["POST"])
def login():
    json_body = request.get_json(silent=True)
    data = json_body if isinstance(json_body, dict) else request.form
    result = services.authenticate_user(
        data.get("username"),
        data.get("password"),
    )
    if not result.get("ok"):
        return _json_response(result)

    user = result["user"]
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = user["role"]
    return _json_response(result)


@admin_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@admin_bp.route("/register", methods=["POST"])
def register():
    """Đăng ký công khai: luôn tạo tài khoản customer và đăng nhập ngay."""
    json_body = request.get_json(silent=True)
    data = json_body if isinstance(json_body, dict) else request.form
    result = services.register_user(data)
    if not result.get("ok"):
        return _json_response(result)

    user = result["user"]
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = user["role"]
    return _json_response(result)


@admin_bp.route("/me", methods=["GET"])
@login_required
def me():
    return jsonify(
        {
            "ok": True,
            "user": {
                "id": session["user_id"],
                "username": session["username"],
                "role": session["role"],
            },
        }
    )


@admin_bp.route("/users.html", methods=["GET"])
@role_required("admin")
def users_page():
    return render_template("admin/users.html", active_nav="users")


@admin_bp.route("/orders.html", methods=["GET"])
@role_required("admin")
def orders_page():
    # Trang quản trị bán hàng đã chuyển sang phân hệ staff dùng chung.
    return redirect("/staff/orders.html")


@admin_bp.route("/api/users", methods=["GET"])
@role_required("admin")
def list_users():
    return _json_response(services.list_users())


@admin_bp.route("/api/users", methods=["POST"])
@role_required("admin")
def create_user():
    return _json_response(services.create_user(_extract_json_dict()))


@admin_bp.route("/api/users/<int:user_id>", methods=["PUT"])
@role_required("admin")
def update_user(user_id):
    return _json_response(
        services.update_user(
            user_id,
            _extract_json_dict(),
            actor_id=session.get("user_id"),
        )
    )


@admin_bp.route("/api/users/<int:user_id>/toggle-lock", methods=["POST"])
@role_required("admin")
def toggle_user_lock(user_id):
    return _json_response(
        services.toggle_user_lock(
            user_id,
            actor_id=session.get("user_id"),
        )
    )


@admin_bp.route("/api/users/<int:user_id>", methods=["DELETE"])
@role_required("admin")
def delete_user(user_id):
    return _json_response(
        services.delete_user(
            user_id,
            actor_id=session.get("user_id"),
        )
    )
