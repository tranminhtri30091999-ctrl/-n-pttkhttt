"""Nghiệp vụ trang sản phẩm & giỏ hàng của khách hàng: tìm kiếm, lọc giá, giỏ hàng, đặt hàng."""

import re
import sqlite3

from database.db_helper import get_db

_PHONE_PATTERN = re.compile(r"^[0-9+\-\s().]+$")


def _parse_price(raw):
    """Chuỗi giá từ form -> float; rỗng/không hợp lệ -> None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def get_user_status(user_id):
    """Trả về 'active', 'locked', hoặc 'missing' cho user trong phiên đăng nhập."""
    if not user_id:
        return "missing"
    db = get_db()
    try:
        cols = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        if "is_active" in cols:
            row = db.execute(
                "SELECT is_active FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if row is None:
                return "missing"
            return "active" if int(row["is_active"]) == 1 else "locked"
        row = db.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        return "active" if row is not None else "missing"
    finally:
        db.close()


def list_products(search="", min_price="", max_price=""):
    """Danh sách sản phẩm còn tồn kho (stock > 0), lọc theo tên/mô tả và khoảng giá."""
    db = get_db()
    try:
        # Chỉ bán hàng còn tồn kho: hết hàng thì không hiển thị.
        clauses = ["stock > 0"]
        params = []

        search = (search or "").strip()
        if search:
            like = f"%{search}%"
            clauses.append("(name LIKE ? OR COALESCE(description, '') LIKE ?)")
            params.extend([like, like])

        min_value = _parse_price(min_price)
        if min_value is not None:
            clauses.append("price >= ?")
            params.append(min_value)

        max_value = _parse_price(max_price)
        if max_value is not None:
            clauses.append("price <= ?")
            params.append(max_value)

        rows = db.execute(
            f"""
            SELECT id, name, price, stock, description, image_url
              FROM products
             WHERE {' AND '.join(clauses)}
             ORDER BY id
            """,
            params,
        ).fetchall()
        return {"ok": True, "products": [dict(row) for row in rows]}
    finally:
        db.close()


# ---------- Giỏ hàng (lưu trong session) ----------


def _normalize_cart(raw_cart):
    """Session cart -> {int id: int qty}.

    JSON của Flask đổi key int thành str sau mỗi request, nên phải chuẩn hóa
    về int ở mọi điểm vào để không trộn 2 kiểu key (sorted() sẽ ném TypeError).
    """
    cart = {}
    if not isinstance(raw_cart, dict):
        return cart
    for key, value in raw_cart.items():
        if isinstance(key, bool) or isinstance(value, bool):
            continue
        try:
            product_id = int(key)
            quantity = int(value)
        except (TypeError, ValueError):
            continue
        if product_id > 0 and quantity > 0:
            cart[product_id] = quantity
    return cart


def get_cart_items(cart):
    """Giỏ hàng session -> danh sách item kèm trạng thái tồn kho thực tế và tổng tiền."""
    normalized = _normalize_cart(cart)
    if not normalized:
        return {"items": [], "count": 0, "subtotal": 0.0, "has_issues": False}

    db = get_db()
    try:
        placeholders = ", ".join("?" for _ in normalized)
        rows = db.execute(
            f"SELECT id, name, price, stock, image_url FROM products WHERE id IN ({placeholders})",
            tuple(normalized.keys()),
        ).fetchall()
        products_by_id = {row["id"]: row for row in rows}

        items = []
        for product_id, quantity in sorted(normalized.items()):
            row = products_by_id.get(product_id)
            if row is None:
                items.append(
                    {
                        "id": product_id,
                        "name": f"Sản phẩm #{product_id} (đã ngừng kinh doanh)",
                        "price": 0.0,
                        "stock": 0,
                        "image_url": "",
                        "quantity": quantity,
                        "line_total": 0.0,
                        "available": False,
                        "issue": "Sản phẩm không còn tồn tại trong thực đơn",
                    }
                )
                continue

            stock = row["stock"]
            issue = None
            available = True
            if stock <= 0:
                available = False
                issue = "Sản phẩm đã hết hàng"
            elif stock < quantity:
                available = False
                issue = f"Chỉ còn {stock} ly trong kho"

            items.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "price": row["price"],
                    "stock": stock,
                    "image_url": row["image_url"] or "",
                    "quantity": quantity,
                    "line_total": row["price"] * quantity,
                    "available": available,
                    "issue": issue,
                }
            )

        return {
            "items": items,
            "count": sum(item["quantity"] for item in items),
            "subtotal": sum(item["line_total"] for item in items),
            "has_issues": any(not item["available"] for item in items),
        }
    finally:
        db.close()


def add_to_cart(cart, product_id, quantity=1):
    """Thêm sản phẩm vào giỏ. Trả về (giỏ hàng mới, lỗi | None)."""
    cart = _normalize_cart(cart)
    if isinstance(product_id, bool) or product_id <= 0:
        return cart, "Sản phẩm không hợp lệ"
    if isinstance(quantity, bool):
        return cart, "Số lượng không hợp lệ"
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        return cart, "Số lượng không hợp lệ"
    if quantity < 1:
        return cart, "Số lượng phải lớn hơn 0"

    db = get_db()
    try:
        row = db.execute(
            "SELECT name, stock FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if row is None:
            return cart, "Không tìm thấy sản phẩm"
        if row["stock"] <= 0:
            return cart, f"Sản phẩm '{row['name']}' đã hết hàng"

        new_quantity = cart.get(product_id, 0) + quantity
        if new_quantity > row["stock"]:
            return (
                cart,
                f"Sản phẩm '{row['name']}' chỉ còn {row['stock']} ly trong kho",
            )
        cart[product_id] = new_quantity
        return cart, None
    finally:
        db.close()


def set_cart_quantity(cart, product_id, quantity):
    """Đặt lại số lượng một mục (<= 0 = xóa khỏi giỏ). Trả về (giỏ hàng, lỗi | None)."""
    cart = _normalize_cart(cart)
    if isinstance(product_id, bool) or product_id <= 0:
        return cart, "Sản phẩm không hợp lệ"
    if isinstance(quantity, bool):
        return cart, "Số lượng không hợp lệ"
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        return cart, "Số lượng không hợp lệ"

    if quantity <= 0:
        cart.pop(product_id, None)
        return cart, None

    db = get_db()
    try:
        row = db.execute(
            "SELECT name, stock FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if row is None:
            return cart, "Không tìm thấy sản phẩm"
        if row["stock"] <= 0:
            return cart, f"Sản phẩm '{row['name']}' đã hết hàng"
        if quantity > row["stock"]:
            return (
                cart,
                f"Sản phẩm '{row['name']}' chỉ còn {row['stock']} ly trong kho",
            )
        cart[product_id] = quantity
        return cart, None
    finally:
        db.close()


def remove_from_cart(cart, product_id):
    cart = _normalize_cart(cart)
    cart.pop(product_id, None)
    return cart


# ---------- Đặt hàng ----------


def create_order(user_id, cart, name, phone, address):
    """Tạo đơn hàng 'pending' từ giỏ hàng. Trả về (kết quả, giỏ hàng còn lại)."""
    name = name.strip() if isinstance(name, str) else ""
    phone = phone.strip() if isinstance(phone, str) else ""
    address = address.strip() if isinstance(address, str) else ""
    if not name or not phone or not address:
        return {
            "ok": False,
            "error": "Vui lòng nhập đầy đủ họ tên, số điện thoại và địa chỉ",
        }, cart

    digits = re.sub(r"\D", "", phone)
    if not _PHONE_PATTERN.fullmatch(phone) or not (9 <= len(digits) <= 15):
        return {
            "ok": False,
            "error": "Số điện thoại không hợp lệ (cần 9–15 chữ số)",
        }, cart

    normalized = _normalize_cart(cart)
    if not normalized:
        return {"ok": False, "error": "Giỏ hàng trống"}, cart

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        total = 0.0
        lines = []
        for product_id, requested_qty in sorted(normalized.items()):
            row = db.execute(
                "SELECT id, name, price, stock FROM products WHERE id = ?",
                (product_id,),
            ).fetchone()
            if row is None:
                db.rollback()
                return (
                    {
                        "ok": False,
                        "error": f"Sản phẩm #{product_id} không còn tồn tại trong thực đơn",
                    },
                    cart,
                )
            if row["stock"] <= 0:
                db.rollback()
                return (
                    {
                        "ok": False,
                        "error": f"Sản phẩm '{row['name']}' đã hết hàng",
                    },
                    cart,
                )
            if row["stock"] < requested_qty:
                db.rollback()
                return (
                    {
                        "ok": False,
                        "error": (
                            f"Sản phẩm '{row['name']}' chỉ còn {row['stock']} ly"
                            f" (bạn đang đặt {requested_qty} ly)"
                        ),
                    },
                    cart,
                )
            # Giá lấy từ CSDL tại thời điểm đặt, không nhận từ client.
            total += row["price"] * requested_qty
            lines.append((row["id"], requested_qty, row["price"]))

        cursor = db.execute(
            """
            INSERT INTO orders (customer_id, status, total,
                                receiver_name, receiver_phone, receiver_address,
                                created_at)
            VALUES (?, 'pending', ?, ?, ?, ?, datetime('now', 'localtime'))
            """,
            (user_id, total, name, phone, address),
        )
        order_id = cursor.lastrowid
        for product_id, quantity, price in lines:
            db.execute(
                """
                INSERT INTO order_items (order_id, product_id, quantity, price)
                VALUES (?, ?, ?, ?)
                """,
                (order_id, product_id, quantity, price),
            )
        db.commit()
    except sqlite3.Error:
        db.rollback()
        return {"ok": False, "error": "Không tạo được đơn hàng"}, cart
    finally:
        db.close()

    # Đặt thành công: làm rỗng giỏ hàng.
    return (
        {"ok": True, "order": {"id": order_id, "total": total}},
        {},
    )
