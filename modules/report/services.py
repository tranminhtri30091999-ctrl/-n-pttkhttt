"""Nghiệp vụ hóa đơn & báo cáo: tạo hóa đơn, tra cứu và thống kê doanh thu."""

from datetime import datetime, timedelta

from database.db_helper import get_db
from modules.products.services import LOW_STOCK_THRESHOLD

# Giới hạn số ngày vẽ lên biểu đồ để tránh chuỗi dữ liệu quá dài.
MAX_CHART_DAYS = 90


def create_invoice(order_id):
    db = get_db()
    try:
        order = db.execute(
            """
            SELECT o.id, o.total, o.status, o.customer_id, u.username AS customer
              FROM orders o
              LEFT JOIN users u ON u.id = o.customer_id
             WHERE o.id = ?
            """,
            (order_id,),
        ).fetchone()
        if order is None:
            return {"ok": False, "error": "Không tìm thấy đơn hàng"}

        # Trang Hóa đơn chỉ lưu trữ đơn đã duyệt: chặn in đơn khác trạng thái.
        if order["status"] != "approved":
            return {"ok": False, "error": "Chỉ in được hóa đơn của đơn đã duyệt"}

        # order_id UNIQUE: in lại đơn đã có hóa đơn thì lấy bản ghi cũ.
        db.execute(
            "INSERT OR IGNORE INTO invoices (order_id, issued_at)"
            " VALUES (?, datetime('now', 'localtime'))",
            (order_id,),
        )
        db.commit()
        invoice = db.execute(
            "SELECT id, issued_at FROM invoices WHERE order_id = ?",
            (order_id,),
        ).fetchone()

        items = db.execute(
            """
            SELECT COALESCE(p.name, 'Sản phẩm đã ngừng kinh doanh') AS name,
                   oi.quantity, oi.price
              FROM order_items oi
              LEFT JOIN products p ON p.id = oi.product_id
             WHERE oi.order_id = ?
            """,
            (order_id,),
        ).fetchall()

        return {
            "ok": True,
            "invoice": {
                "id": invoice["id"],
                "order_id": order_id,
                "issued_at": invoice["issued_at"],
                "customer": order["customer"]
                or f"Khách hàng #{order['customer_id']}",
                "total": order["total"],
                "items": [
                    {
                        "name": item["name"],
                        "quantity": item["quantity"],
                        "price": item["price"],
                    }
                    for item in items
                ],
            },
        }
    finally:
        db.close()


def list_invoices(search="", date_from="", date_to=""):
    """Danh sách hóa đơn kèm chi tiết mặt hàng, lọc theo từ khóa / khoảng ngày.

    Chỉ hóa đơn của đơn hàng đã được duyệt mới được lưu trữ tại đây.
    """
    db = get_db()
    try:
        clauses = ["o.status = 'approved'"]
        params = []

        search = (search or "").strip()
        if search:
            like = f"%{search}%"
            clauses.append(
                "(CAST(i.id AS TEXT) LIKE ?"
                " OR ('HD' || CAST(i.id AS TEXT)) LIKE ?"
                " OR CAST(i.order_id AS TEXT) LIKE ?"
                " OR ('#' || CAST(i.order_id AS TEXT)) LIKE ?"
                " OR COALESCE(u.username, '') LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        if date_from:
            clauses.append("date(i.issued_at) >= date(?)")
            params.append(date_from)
        if date_to:
            clauses.append("date(i.issued_at) <= date(?)")
            params.append(date_to)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = db.execute(
            f"""
            SELECT i.id, i.issued_at, i.order_id,
                   o.total, o.customer_id, u.username AS customer
              FROM invoices i
              JOIN orders o ON o.id = i.order_id
              LEFT JOIN users u ON u.id = o.customer_id
              {where}
              ORDER BY i.id DESC
            """,
            params,
        ).fetchall()

        invoices = []
        for row in rows:
            items = db.execute(
                """
                SELECT COALESCE(p.name, 'Sản phẩm đã ngừng kinh doanh') AS name,
                       oi.quantity, oi.price
                  FROM order_items oi
                  LEFT JOIN products p ON p.id = oi.product_id
                 WHERE oi.order_id = ?
                """,
                (row["order_id"],),
            ).fetchall()
            invoices.append(
                {
                    "id": row["id"],
                    "order_id": row["order_id"],
                    "issued_at": row["issued_at"],
                    "customer": row["customer"]
                    or f"Khách hàng #{row['customer_id']}",
                    "total": row["total"],
                    "items": [
                        {
                            "name": item["name"],
                            "quantity": item["quantity"],
                            "price": item["price"],
                        }
                        for item in items
                    ],
                }
            )

        kpis = {
            "count": len(invoices),
            "revenue": sum(invoice["total"] for invoice in invoices),
            # Tổng số hóa đơn lưu trữ = hóa đơn của đơn đã duyệt (không lọc ngày/từ khóa).
            "all_count": db.execute(
                "SELECT COUNT(*) FROM invoices i"
                " JOIN orders o ON o.id = i.order_id"
                " WHERE o.status = 'approved'"
            ).fetchone()[0],
        }
        return {"ok": True, "invoices": invoices, "kpis": kpis}
    finally:
        db.close()


def _parse_date(raw):
    """Chuỗi YYYY-MM-DD -> date, rỗng/không hợp lệ -> None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def dashboard_stats(date_from="", date_to=""):
    """Chỉ số bán hàng, doanh thu theo ngày, sản phẩm bán chạy và tồn kho thấp.

    Quy ước kỳ lọc [from, to]:
    - ``revenue``, ``revenue_by_day``, ``top_products``: theo ``date(approved_at)`` của đơn đã duyệt.
    - ``orders``, ``approved``, ``cancelled``: theo ``date(created_at)`` của đơn tạo trong kỳ.
    - ``pending``, ``customers``: số lượng hiện hành toàn hệ thống.
    """
    db = get_db()
    try:
        today = datetime.now().date()
        end = _parse_date(date_to) or today
        start = _parse_date(date_from) or (end - timedelta(days=6))
        if start > end:
            start, end = end, start
        # Không kéo chuỗi ngày quá dài (vẫn giữ nguyên mốc kết thúc).
        if (end - start).days >= MAX_CHART_DAYS:
            start = end - timedelta(days=MAX_CHART_DAYS - 1)
        start_s, end_s = start.isoformat(), end.isoformat()

        revenue = db.execute(
            """
            SELECT COALESCE(SUM(total), 0) FROM orders
             WHERE status = 'approved'
               AND date(approved_at) BETWEEN date(?) AND date(?)
            """,
            (start_s, end_s),
        ).fetchone()[0]
        order_summary = db.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END), 0) AS approved,
                   COALESCE(SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END), 0) AS cancelled
              FROM orders
             WHERE date(created_at) BETWEEN date(?) AND date(?)
            """,
            (start_s, end_s),
        ).fetchone()
        kpis = {
            "revenue": revenue,
            "orders": order_summary["total"],
            "approved": order_summary["approved"],
            "cancelled": order_summary["cancelled"],
            "pending": db.execute(
                "SELECT COUNT(*) FROM orders WHERE status = 'pending'"
            ).fetchone()[0],
            "customers": db.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'customer'"
            ).fetchone()[0],
        }

        # Doanh thu theo ngày (đơn đã duyệt), lấp đầy các ngày không có giao dịch.
        daily_rows = db.execute(
            """
            SELECT date(approved_at) AS day, SUM(total) AS revenue FROM orders
             WHERE status = 'approved'
               AND date(approved_at) BETWEEN date(?) AND date(?)
             GROUP BY date(approved_at)
            """,
            (start_s, end_s),
        ).fetchall()
        daily_map = {row["day"]: row["revenue"] for row in daily_rows}

        revenue_by_day = []
        day = start
        while day <= end:
            key = day.isoformat()
            revenue_by_day.append(
                {"date": key, "revenue": daily_map.get(key, 0)}
            )
            day += timedelta(days=1)

        top_products = [
            dict(row)
            for row in db.execute(
                """
                SELECT p.id, p.name,
                       SUM(oi.quantity) AS quantity,
                       SUM(oi.quantity * oi.price) AS revenue
                  FROM order_items oi
                  JOIN orders o ON o.id = oi.order_id
                  JOIN products p ON p.id = oi.product_id
                 WHERE o.status = 'approved'
                   AND date(o.approved_at) BETWEEN date(?) AND date(?)
                 GROUP BY p.id, p.name
                 ORDER BY quantity DESC, revenue DESC
                 LIMIT 5
                """,
                (start_s, end_s),
            ).fetchall()
        ]

        low_stock = [
            dict(row)
            for row in db.execute(
                """
                SELECT id, name, stock FROM products
                 WHERE stock <= ?
                 ORDER BY stock ASC, name
                 LIMIT 8
                """,
                (LOW_STOCK_THRESHOLD,),
            ).fetchall()
        ]

        return {
            "ok": True,
            "range": {"from": start_s, "to": end_s},
            "kpis": kpis,
            "revenue_by_day": revenue_by_day,
            "top_products": top_products,
            "low_stock": low_stock,
            "low_stock_threshold": LOW_STOCK_THRESHOLD,
        }
    finally:
        db.close()
