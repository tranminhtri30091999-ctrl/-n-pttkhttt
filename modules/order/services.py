"""Nghiệp vụ đơn hàng: danh sách/lọc, duyệt đơn, hủy đơn + tồn kho."""

import sqlite3

from database.db_helper import get_db

STATUS_LABELS = {
    "pending": "Chờ duyệt",
    "approved": "Đã duyệt",
    "cancelled": "Đã huỷ",
}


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
                    # Thông tin người nhận do khách nhập khi đặt hàng.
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


def approve_order(order_id):
    """Duyệt đơn đang chờ trong transaction nguyên tử và kiểm tra đủ tồn kho."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        order = db.execute(
            "SELECT status FROM orders WHERE id = ?", (order_id,)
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

        for item in items:
            qty = item["quantity"]
            if qty is None or qty <= 0:
                db.rollback()
                return {
                    "ok": False,
                    "error": "Số lượng sản phẩm trong đơn hàng không hợp lệ",
                }
            cursor = db.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
                (qty, item["product_id"], qty),
            )
            if cursor.rowcount != 1:
                # Rollback trước khi đọc lại tồn kho thực tế (tránh số liệu dở dang nếu trùng dòng SP).
                db.rollback()
                product = db.execute(
                    "SELECT name, stock FROM products WHERE id = ?",
                    (item["product_id"],),
                ).fetchone()
                if product is None:
                    return {
                        "ok": False,
                        "error": (
                            f"Sản phẩm #{item['product_id']} đã ngừng kinh doanh "
                            "hoặc không còn tồn tại"
                        ),
                    }
                return {
                    "ok": False,
                    "error": (
                        f"Không đủ tồn kho cho sản phẩm '{product['name']}' "
                        f"(còn {product['stock']}, cần {qty})"
                    ),
                }

        db.execute(
            "UPDATE orders SET status = 'approved',"
            " approved_at = datetime('now', 'localtime') WHERE id = ?",
            (order_id,),
        )
        # Duyệt đơn = phát hành hóa đơn: trang Hóa đơn & Lưu trữ sẽ đủ đơn đã duyệt.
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


def cancel_order(order_id):
    """Hủy đơn hàng trong transaction nguyên tử; hoàn trả tồn kho nếu đơn đã duyệt."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        order = db.execute(
            "SELECT status FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if order is None:
            db.rollback()
            return {"ok": False, "error": "Không tìm thấy đơn hàng"}
        if order["status"] == "cancelled":
            db.rollback()
            return {"ok": False, "error": "Đơn hàng đã bị hủy trước đó"}
        if order["status"] not in ("pending", "approved"):
            db.rollback()
            return {
                "ok": False,
                "error": "Không thể hủy đơn hàng ở trạng thái hiện tại",
            }

        # Đơn đã duyệt đã từng trừ kho: hủy thì hoàn trả lại số lượng ly.
        if order["status"] == "approved":
            items = db.execute(
                "SELECT product_id, quantity FROM order_items WHERE order_id = ?",
                (order_id,),
            ).fetchall()
            for item in items:
                qty = item["quantity"]
                if qty is not None and qty > 0:
                    db.execute(
                        "UPDATE products SET stock = stock + ? WHERE id = ?",
                        (qty, item["product_id"]),
                    )

        db.execute(
            "UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,)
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
