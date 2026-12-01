"""Nghiệp vụ quản trị tài khoản và xác thực người dùng."""

import sqlite3

from werkzeug.security import check_password_hash, generate_password_hash

from database.db_helper import get_db

VALID_ROLES = ("admin", "staff", "customer")
USER_SELECT_COLUMNS = "id, username, role, is_active, created_at"
MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 32
MIN_PASSWORD_LENGTH = 6


def _error_result(message, status=400):
    return {"ok": False, "error": message, "status": status}


def _fetch_user(db, user_id):
    """Truy vấn bản ghi người dùng theo ID."""
    return db.execute(
        f"SELECT {USER_SELECT_COLUMNS} FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()


def _row_to_user(row):
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "is_active": int(row["is_active"]),
        "created_at": row["created_at"],
    }


def _parse_is_active(raw_value):
    """Chuẩn hóa trạng thái hoạt động về 0 (khóa) hoặc 1 (hoạt động)."""
    if isinstance(raw_value, bool):
        return (1 if raw_value else 0), None
    if isinstance(raw_value, int) and raw_value in (0, 1):
        return raw_value, None
    if isinstance(raw_value, str):
        normalized = raw_value.strip().lower()
        if normalized in ("1", "true"):
            return 1, None
        if normalized in ("0", "false"):
            return 0, None
    return None, "Trạng thái tài khoản không hợp lệ"


def authenticate_user(username, password):
    """Xác thực đăng nhập và từ chối tài khoản đã bị khóa."""
    username = (username or "").strip()
    password = password or ""

    db = get_db()
    try:
        user = db.execute(
            "SELECT id, username, password_hash, role, is_active"
            " FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        db.close()

    if user is None or not check_password_hash(user["password_hash"], password):
        return _error_result("Invalid username or password", 401)
    if not user["is_active"]:
        return _error_result("Tài khoản đã bị khóa", 403)

    return {
        "ok": True,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "role": user["role"],
        },
    }


def get_user_by_id(user_id):
    """Lấy thông tin tài khoản hiện tại để xác thực phiên đăng nhập."""
    db = get_db()
    try:
        row = _fetch_user(db, user_id)
        return _row_to_user(row) if row is not None else None
    finally:
        db.close()


def list_users():
    """Trả về danh sách tài khoản cùng trạng thái hoạt động."""
    db = get_db()
    try:
        rows = db.execute(
            f"SELECT {USER_SELECT_COLUMNS} FROM users ORDER BY id"
        ).fetchall()
        return {"ok": True, "users": [_row_to_user(row) for row in rows]}
    finally:
        db.close()


def _create_user(username, password, role, is_active=1, exists_error="Username already exists"):
    """Tạo bản ghi người dùng; trả về (kết quả, user) với user là None khi lỗi."""
    db = get_db()
    try:
        try:
            cursor = db.execute(
                "INSERT INTO users (username, password_hash, role, is_active)"
                " VALUES (?, ?, ?, ?)",
                (username, generate_password_hash(password), role, is_active),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return _error_result(exists_error, 409), None

        row = _fetch_user(db, cursor.lastrowid)
        return {"ok": True}, _row_to_user(row)
    finally:
        db.close()


def _validate_credentials(username, password):
    """Kiểm tra định dạng tên đăng nhập và mật khẩu; trả về lỗi nếu không hợp lệ."""
    if len(username) < MIN_USERNAME_LENGTH:
        return _error_result(
            f"Tên đăng nhập cần ít nhất {MIN_USERNAME_LENGTH} ký tự", 400
        )
    if len(username) > MAX_USERNAME_LENGTH:
        return _error_result(
            f"Tên đăng nhập tối đa {MAX_USERNAME_LENGTH} ký tự", 400
        )
    if any(ch.isspace() for ch in username):
        return _error_result("Tên đăng nhập không được chứa khoảng trắng", 400)
    if len(password) < MIN_PASSWORD_LENGTH:
        return _error_result(
            f"Mật khẩu cần ít nhất {MIN_PASSWORD_LENGTH} ký tự", 400
        )
    return None


def register_user(payload):
    """Đăng ký tài khoản khách hàng mới (luôn gắn vai trò customer)."""
    payload = payload or {}
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""

    if not username or not password:
        return _error_result("Tên đăng nhập và mật khẩu là bắt buộc", 400)

    error = _validate_credentials(username, password)
    if error:
        return error

    result, user = _create_user(
        username,
        password,
        role="customer",
        is_active=1,
        exists_error="Tên đăng nhập đã tồn tại",
    )
    if not result.get("ok"):
        return result
    return {"ok": True, "user": user}


def create_user(payload):
    """Kiểm tra dữ liệu và tạo tài khoản mới (quản trị viên)."""
    payload = payload or {}
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    role = payload.get("role") or "customer"

    if not username or not password:
        return _error_result("Username and password are required", 400)
    if role not in VALID_ROLES:
        return _error_result("Invalid role", 400)

    is_active = 1
    if "is_active" in payload and payload.get("is_active") is not None:
        is_active, err = _parse_is_active(payload.get("is_active"))
        if err:
            return _error_result(err, 400)

    result, user = _create_user(username, password, role, is_active)
    if not result.get("ok"):
        return result
    return {"ok": True, "user": user}


def update_user(user_id, payload, actor_id=None):
    """Cập nhật thông tin tài khoản, vai trò, mật khẩu hoặc trạng thái khóa."""
    payload = payload or {}
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    role = payload.get("role")

    if role is not None and role not in VALID_ROLES:
        return _error_result("Invalid role", 400)

    has_is_active = "is_active" in payload and payload.get("is_active") is not None
    is_active = None
    if has_is_active:
        is_active, err = _parse_is_active(payload.get("is_active"))
        if err:
            return _error_result(err, 400)
        if is_active == 0 and actor_id is not None and user_id == actor_id:
            return _error_result("Không thể khóa tài khoản đang đăng nhập", 400)

    db = get_db()
    try:
        existing = _fetch_user(db, user_id)
        if existing is None:
            return _error_result("User not found", 404)

        fields = []
        values = []
        if username:
            fields.append("username = ?")
            values.append(username)
        if role:
            fields.append("role = ?")
            values.append(role)
        if password:
            fields.append("password_hash = ?")
            values.append(generate_password_hash(password))
        if has_is_active:
            fields.append("is_active = ?")
            values.append(is_active)

        if fields:
            values.append(user_id)
            try:
                db.execute(
                    f"UPDATE users SET {', '.join(fields)} WHERE id = ?",
                    values,
                )
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                return _error_result("Username already exists", 409)

        row = _fetch_user(db, user_id)
        return {"ok": True, "user": _row_to_user(row)}
    finally:
        db.close()


def toggle_user_lock(user_id, actor_id=None):
    """Đảo trạng thái khóa/mở khóa tài khoản (chặn tự khóa chính mình)."""
    if actor_id is not None and user_id == actor_id:
        return _error_result("Không thể khóa tài khoản đang đăng nhập", 400)

    db = get_db()
    try:
        existing = _fetch_user(db, user_id)
        if existing is None:
            return _error_result("User not found", 404)

        new_is_active = 0 if existing["is_active"] else 1
        db.execute(
            "UPDATE users SET is_active = ? WHERE id = ?",
            (new_is_active, user_id),
        )
        db.commit()
        row = _fetch_user(db, user_id)
        return {"ok": True, "user": _row_to_user(row)}
    finally:
        db.close()


def delete_user(user_id, actor_id=None):
    """Xóa tài khoản nếu không phải chính mình và chưa có đơn hàng tham chiếu."""
    if actor_id is not None and user_id == actor_id:
        return _error_result("Cannot delete your own account", 400)

    db = get_db()
    try:
        existing = _fetch_user(db, user_id)
        if existing is None:
            return _error_result("User not found", 404)

        referenced = db.execute(
            "SELECT 1 FROM orders WHERE customer_id = ? LIMIT 1",
            (user_id,),
        ).fetchone()
        if referenced is not None:
            return _error_result(
                "Không thể xóa tài khoản đã có đơn hàng. Hãy dùng chức năng khóa tài khoản.",
                409,
            )

        try:
            db.execute("DELETE FROM users WHERE id = ?", (user_id,))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return _error_result(
                "Không thể xóa tài khoản đã có đơn hàng. Hãy dùng chức năng khóa tài khoản.",
                409,
            )
        return {"ok": True}
    finally:
        db.close()
