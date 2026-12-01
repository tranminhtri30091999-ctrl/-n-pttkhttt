"""Nghiệp vụ trang sản phẩm & giỏ hàng của khách hàng."""

import math
import re

from database.db_helper import get_db

_PHONE_PATTERN = re.compile(r"^[0-9+\-\s().]+$")


def _parse_price(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def get_user_status(user_id):
    if not user_id:
        return "missing"
    db = get_db()
    try:
        cols = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        if "is_active" in cols:
            row = db.execute("SELECT is_active FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                return "missing"
            return "active" if int(row["is_active"]) == 1 else "locked"
        row = db.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        return "active" if row is not None else "missing"
    finally:
        db.close()


def list_products(search="", min_price="", max_price="", category=""):
    """Trả về mọi sản phẩm để hết hàng vẫn được hiển thị và mờ nút mua."""
    db = get_db()
    try:
        clauses = []
        params = []
        keyword = (search or "").strip()
        if keyword:
            like = f"%{keyword}%"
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
        category = (category or "").strip()
        if category:
            clauses.append("category = ?")
            params.append(category)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = db.execute(
            f"""SELECT id, name, price, stock, description, image_url,
                       COALESCE(NULLIF(TRIM(category), ''), 'Khác') AS category
                  FROM products {where} ORDER BY id""",
            params,
        ).fetchall()
        return {"ok": True, "products": [dict(row) for row in rows]}
    finally:
        db.close()


def _normalize_cart(raw_cart):
    cart = {}
    if not isinstance(raw_cart, dict):
        return cart
    for key, value in raw_cart.items():
        if isinstance(key, bool) or isinstance(value, bool):
            continue
        try:
            product_id, quantity = int(key), int(value)
        except (TypeError, ValueError):
            continue
        if product_id > 0 and quantity > 0:
            cart[product_id] = quantity
    return cart


def get_cart_items(cart):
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
        products = {row["id"]: row for row in rows}
        items = []
        for product_id, quantity in sorted(normalized.items()):
            row = products.get(product_id)
            if row is None:
                items.append({
                    "id": product_id, "name": f"Sản phẩm #{product_id} (đã ngừng kinh doanh)",
                    "price": 0.0, "stock": 0, "image_url": "", "quantity": quantity,
                    "line_total": 0.0, "available": False,
                    "issue": "Sản phẩm không còn tồn tại trong thực đơn",
                })
                continue
            stock = row["stock"]
            issue = None
            if stock <= 0:
                issue = "Sản phẩm đã hết hàng"
            elif stock < quantity:
                issue = f"Chỉ còn {stock} ly trong kho"
            items.append({
                "id": row["id"], "name": row["name"], "price": row["price"],
                "stock": stock, "image_url": row["image_url"] or "", "quantity": quantity,
                "line_total": row["price"] * quantity, "available": issue is None, "issue": issue,
            })
        return {
            "items": items,
            "count": sum(item["quantity"] for item in items),
            "subtotal": sum(item["line_total"] for item in items),
            "has_issues": any(not item["available"] for item in items),
        }
    finally:
        db.close()


def add_to_cart(cart, product_id, quantity=1):
    cart = _normalize_cart(cart)
    if isinstance(product_id, bool) or product_id <= 0 or isinstance(quantity, bool):
        return cart, "Sản phẩm hoặc số lượng không hợp lệ"
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        return cart, "Số lượng không hợp lệ"
    if quantity < 1:
        return cart, "Số lượng phải lớn hơn 0"
    db = get_db()
    try:
        row = db.execute("SELECT name, stock FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None:
            return cart, "Không tìm thấy sản phẩm"
        if row["stock"] <= 0:
            return cart, f"Sản phẩm '{row['name']}' đã hết hàng"
        new_quantity = cart.get(product_id, 0) + quantity
        if new_quantity > row["stock"]:
            return cart, f"Sản phẩm '{row['name']}' chỉ còn {row['stock']} ly trong kho"
        cart[product_id] = new_quantity
        return cart, None
    finally:
        db.close()


def set_cart_quantity(cart, product_id, quantity):
    cart = _normalize_cart(cart)
    if isinstance(product_id, bool) or product_id <= 0 or isinstance(quantity, bool):
        return cart, "Sản phẩm hoặc số lượng không hợp lệ"
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        return cart, "Số lượng không hợp lệ"
    if quantity <= 0:
        cart.pop(product_id, None)
        return cart, None
    db = get_db()
    try:
        row = db.execute("SELECT name, stock FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None:
            return cart, "Không tìm thấy sản phẩm"
        if row["stock"] <= 0 or quantity > row["stock"]:
            return cart, f"Số lượng vượt quá tồn kho của sản phẩm '{row['name']}'"
        cart[product_id] = quantity
        return cart, None
    finally:
        db.close()


def remove_from_cart(cart, product_id):
    return {key: value for key, value in _normalize_cart(cart).items() if key != product_id}
