"""Nghiệp vụ trang sản phẩm & giỏ hàng của khách hàng: tìm kiếm, lọc giá, giỏ hàng, đặt hàng."""

import sqlite3

from database.db_helper import get_db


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
    for key, value in (raw_cart or {}).items():
        try:
            product_id = int(key)
            quantity = int(value)
        except (TypeError, ValueError):
            continue
        if product_id > 0 and quantity > 0:
            cart[product_id] = quantity
    return cart


def get_cart_items(cart):
    """Giỏ hàng session -> danh sách item còn bán được (stock > 0) + tổng tiền."""
    db = get_db()
    try:
        items = []
        for product_id, quantity in sorted(_normalize_cart(cart).items()):
            row = db.execute(
                "SELECT id, name, price, stock FROM products"
                " WHERE id = ? AND stock > 0",
                (product_id,),
            ).fetchone()
            if row is None:
                continue  # Đã xóa hoặc hết hàng: không hiển thị.
            quantity = min(quantity, row["stock"])
            items.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "price": row["price"],
                    "stock": row["stock"],
                    "quantity": quantity,
                    "line_total": row["price"] * quantity,
                }
            )
        return {
            "items": items,
            "count": sum(item["quantity"] for item in items),
            "subtotal": sum(item["line_total"] for item in items),
        }
    finally:
        db.close()


def add_to_cart(cart, product_id, quantity=1):
    """Thêm sản phẩm vào giỏ. Trả về (giỏ hàng mới, lỗi | None)."""
    cart = _normalize_cart(cart)
    db = get_db()
    try:
        row = db.execute(
            "SELECT stock FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if row is None:
            return cart, "Không tìm thấy sản phẩm"
        if row["stock"] <= 0:
            return cart, "Sản phẩm đã hết hàng"

        try:
            quantity = int(quantity)
        except (TypeError, ValueError):
            return cart, "Số lượng không hợp lệ"
        if quantity < 1:
            quantity = 1

        new_quantity = cart.get(product_id, 0) + quantity
        # Không cho mua nhiều hơn tồn kho hiện có.
        cart[product_id] = min(new_quantity, row["stock"])
        return cart, None
    finally:
        db.close()


def set_cart_quantity(cart, product_id, quantity):
    """Đặt lại số lượng một mục (0 = xóa khỏi giỏ). Trả về (giỏ hàng, lỗi | None)."""
    cart = _normalize_cart(cart)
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
            "SELECT stock FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if row is None:
            cart.pop(product_id, None)
            return cart, "Không tìm thấy sản phẩm"
        if row["stock"] <= 0:
            cart.pop(product_id, None)
            return cart, "Sản phẩm đã hết hàng"
        cart[product_id] = min(quantity, row["stock"])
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
    name = (name or "").strip()
    phone = (phone or "").strip()
    address = (address or "").strip()
    if not name or not phone or not address:
        return {"ok": False, "error": "Vui lòng nhập đầy đủ họ tên, số điện thoại và địa chỉ"}, cart

    summary = get_cart_items(cart)
    if not summary["items"]:
        return {"ok": False, "error": "Giỏ hàng trống"}, cart

    db = get_db()
    try:
        total = 0.0
        lines = []
        for item in summary["items"]:
            row = db.execute(
                "SELECT price, stock FROM products WHERE id = ?", (item["id"],)
            ).fetchone()
            if row is None or row["stock"] < item["quantity"]:
                return (
                    {"ok": False,
                     "error": f"Sản phẩm '{item['name']}' không còn đủ hàng"},
                    cart,
                )
            # Giá lấy từ CSDL tại thời điểm đặt, không nhận từ client.
            total += row["price"] * item["quantity"]
            lines.append((item["id"], item["quantity"], row["price"]))

        try:
            cursor = db.execute(
                """
                INSERT INTO orders (customer_id, status, total,
                                    receiver_name, receiver_phone, receiver_address)
                VALUES (?, 'pending', ?, ?, ?, ?)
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

        # Đặt thành công: làm rỗng giỏ hàng.
        return (
            {"ok": True, "order": {"id": order_id, "total": total}},
            {},
        )
    finally:
        db.close()
