import re
import sqlite3

from database.db_helper import get_db

STATUS_LABELS = {
    "pending": "Chờ duyệt",
    "approved": "Đã duyệt",
    "cancelled": "Đã huỷ",
}
_PHONE_PATTERN = re.compile(r"^[0-9+\-\s().]+$")


def list_orders(search="", date_from="", date_to=""):
    db = get_db()
    try:
        clauses = []
        params = []

        search = (search or "").strip()
        if search:
            like = f"%{search}%"
            clauses.append(
                "(CAST(o.id AS TEXT) LIKE ?"
                " OR EXISTS (SELECT 1 FROM order_items oi"
                "   JOIN products p ON p.id = oi.product_id"
                "  WHERE oi.order_id = o.id AND p.name LIKE ?))"
            )
            params.extend([like, like])

        if date_from:
            clauses.append("date(o.created_at) >= date(?)")
            params.append(date_from)
        if date_to:
            clauses.append("date(o.created_at) <= date(?)")
            params.append(date_to)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = db.execute(
            f"""
            SELECT o.id, o.customer_id, o.status, o.total, o.created_at,
                   o.receiver_name, o.receiver_phone, o.receiver_address,
                   u.username AS customer
              FROM orders o
              LEFT JOIN users u ON u.id = o.customer_id
              {where}
              ORDER BY o.id DESC
            """,
            params,
        ).fetchall()

        orders = []
        for row in rows:
            items = db.execute(
                """
                SELECT COALESCE(p.name, 'Sản phẩm đã ngừng kinh doanh') AS name,
                       oi.quantity
                  FROM order_items oi
                  LEFT JOIN products p ON p.id = oi.product_id
                 WHERE oi.order_id = ?
                """,
                (row["id"],),
            ).fetchall()
            orders.append(
                {
                    "id": row["id"],
                    "customer": row["customer"] or f"Khách hàng #{row['customer_id']}",
                    "status": row["status"],
                    "status_label": STATUS_LABELS.get(row["status"], row["status"]),
                    "total": row["total"],
                    "created_at": row["created_at"],
                    "receiver": (
                        {
                            "name": row["receiver_name"],
                            "phone": row["receiver_phone"] or "",
                            "address": row["receiver_address"] or "",
                        }
                        if row["receiver_name"]
                        else None
                    ),
                    "items": [
                        {"name": item["name"], "quantity": item["quantity"]}
                        for item in items
                    ],
                }
            )

        kpis = {
            "pending": db.execute(
                "SELECT COUNT(*) FROM orders WHERE status = 'pending'"
            ).fetchone()[0],
            "approved_today": db.execute(
                "SELECT COUNT(*) FROM orders"
                " WHERE status = 'approved'"
                " AND date(approved_at) = date('now', 'localtime')"
            ).fetchone()[0],
            "stock": db.execute(
                "SELECT COALESCE(SUM(stock), 0) FROM products"
            ).fetchone()[0],
        }
        return {"ok": True, "orders": orders, "kpis": kpis}
    finally:
        db.close()


def create_reserved_order(user_id, cart, name, phone, address):
    """Create a pending order and reserve its stock atomically."""
    name = name.strip() if isinstance(name, str) else ""
    phone = phone.strip() if isinstance(phone, str) else ""
    address = address.strip() if isinstance(address, str) else ""
    if not name or not phone or not address or len(name) > 100 or len(phone) > 20 or len(address) > 300:
        return {"ok": False, "error": "Vui lòng nhập thông tin nhận hàng hợp lệ"}, cart
    digits = re.sub(r"\D", "", phone)
    if not _PHONE_PATTERN.fullmatch(phone) or not 9 <= len(digits) <= 15:
        return {"ok": False, "error": "Số điện thoại không hợp lệ (cần 9–15 chữ số)"}, cart

    normalized = {}
    if isinstance(cart, dict):
        for raw_id, raw_quantity in cart.items():
            if isinstance(raw_id, bool) or isinstance(raw_quantity, bool):
                continue
            try:
                product_id, quantity = int(raw_id), int(raw_quantity)
            except (TypeError, ValueError):
                continue
            if product_id > 0 and quantity > 0:
                normalized[product_id] = normalized.get(product_id, 0) + quantity
    if not normalized:
        return {"ok": False, "error": "Giỏ hàng trống"}, cart

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        lines = []
        total = 0.0
        for product_id, quantity in sorted(normalized.items()):
            product = db.execute(
                "SELECT id, name, price, stock FROM products WHERE id = ?",
                (product_id,),
            ).fetchone()
            if product is None:
                db.rollback()
                return {"ok": False, "error": f"Sản phẩm #{product_id} không còn tồn tại"}, cart
            if quantity > product["stock"]:
                db.rollback()
                return {
                    "ok": False,
                    "error": f"Sản phẩm '{product['name']}' chỉ còn {product['stock']} ly trong kho",
                }, cart
            lines.append((product_id, quantity, product["price"]))
            total += product["price"] * quantity

        cursor = db.execute(
            """INSERT INTO orders
                   (customer_id, status, total, receiver_name, receiver_phone,
                    receiver_address, stock_reserved, created_at)
               VALUES (?, 'pending', ?, ?, ?, ?, 1, datetime('now', 'localtime'))""",
            (user_id, total, name, phone, address),
        )
        order_id = cursor.lastrowid
        for product_id, quantity, price in lines:
            updated = db.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
                (quantity, product_id, quantity),
            )
            if updated.rowcount != 1:
                raise sqlite3.IntegrityError("stock changed during order creation")
            db.execute(
                "INSERT INTO order_items (order_id, product_id, quantity, price) VALUES (?, ?, ?, ?)",
                (order_id, product_id, quantity, price),
            )
        db.commit()
        return {"ok": True, "order": {"id": order_id, "total": total}}, {}
    except sqlite3.Error:
        db.rollback()
        return {"ok": False, "error": "Không tạo được đơn hàng; vui lòng thử lại"}, cart
    finally:
        db.close()


def approve_order(order_id):
    """Approve a pending order; do not deduct stock twice if already reserved."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        order = db.execute(
            "SELECT status, stock_reserved FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if order is None:
            db.rollback()
            return {"ok": False, "error": "Không tìm thấy đơn hàng"}
        if order["status"] != "pending":
            db.rollback()
            return {"ok": False, "error": "Chỉ duyệt được đơn đang chờ duyệt"}

        items = db.execute(
            "SELECT product_id, quantity FROM order_items WHERE order_id = ?",
            (order_id,),
        ).fetchall()
        if not items:
            db.rollback()
            return {"ok": False, "error": "Đơn hàng không có sản phẩm nào"}

        if not order["stock_reserved"]:
            for item in items:
                qty = item["quantity"]
                if qty is None or qty <= 0:
                    db.rollback()
                    return {"ok": False, "error": "Số lượng sản phẩm trong đơn hàng không hợp lệ"}
                cursor = db.execute(
                    "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
                    (qty, item["product_id"], qty),
                )
                if cursor.rowcount != 1:
                    db.rollback()
                    return {"ok": False, "error": "Không đủ tồn kho để duyệt đơn hàng"}

        db.execute(
            "UPDATE orders SET status = 'approved', stock_reserved = 1,"
            " approved_at = datetime('now', 'localtime') WHERE id = ?",
            (order_id,),
        )
        # Preserve main's invoice-on-approval behavior.
        db.execute(
            "INSERT OR IGNORE INTO invoices (order_id, issued_at)"
            " VALUES (?, datetime('now', 'localtime'))",
            (order_id,),
        )
        db.commit()
        return {"ok": True}
    except sqlite3.IntegrityError:
        db.rollback()
        return {"ok": False, "error": "Dữ liệu đơn hàng hoặc tồn kho không hợp lệ"}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def cancel_order(order_id, customer_id=None):
    """Cancel an order and release its reservation once, within one transaction."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        query = "SELECT status, stock_reserved FROM orders WHERE id = ?"
        params = [order_id]
        if customer_id is not None:
            query += " AND customer_id = ?"
            params.append(customer_id)
        order = db.execute(query, params).fetchone()
        if order is None:
            db.rollback()
            return {"ok": False, "error": "Không tìm thấy đơn hàng"}
        status = order["status"]
        if status == "cancelled":
            db.rollback()
            return {"ok": False, "error": "Đơn hàng đã bị hủy trước đó"}
        if customer_id is not None and status != "pending":
            db.rollback()
            return {"ok": False, "error": "Khách chỉ có thể hủy đơn đang chờ duyệt"}
        if status not in ("pending", "approved"):
            db.rollback()
            return {"ok": False, "error": "Không thể hủy đơn hàng ở trạng thái hiện tại"}

        # New pending orders reserve stock at checkout. Approved legacy orders have
        # already had stock deducted by the original main workflow.
        should_release = bool(order["stock_reserved"]) or status == "approved"
        if should_release:
            items = db.execute(
                "SELECT product_id, quantity FROM order_items WHERE order_id = ?",
                (order_id,),
            ).fetchall()
            for item in items:
                if item["quantity"] is None or item["quantity"] <= 0:
                    db.rollback()
                    return {"ok": False, "error": "Số lượng sản phẩm trong đơn hàng không hợp lệ"}
                cursor = db.execute(
                    "UPDATE products SET stock = stock + ? WHERE id = ?",
                    (item["quantity"], item["product_id"]),
                )
                if cursor.rowcount != 1:
                    db.rollback()
                    return {"ok": False, "error": "Sản phẩm trong đơn hàng không còn tồn tại"}

        db.execute(
            "UPDATE orders SET status = 'cancelled', stock_reserved = 0 WHERE id = ?",
            (order_id,),
        )
        db.commit()
        return {"ok": True}
    except sqlite3.IntegrityError:
        db.rollback()
        return {"ok": False, "error": "Không thể cập nhật trạng thái đơn hàng"}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
