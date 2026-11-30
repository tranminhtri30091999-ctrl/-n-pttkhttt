"""Nghiệp vụ hóa đơn và báo cáo doanh thu."""

from datetime import date, timedelta

from database.db_helper import get_db
from modules.products.services import LOW_STOCK_THRESHOLD

MAX_CHART_DAYS = 90
MISSING_PRODUCT_NAME = "Sản phẩm đã ngừng kinh doanh"


def _parse_date(value):
    """Chuyển YYYY-MM-DD thành date; trả None nếu rỗng hoặc không hợp lệ."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _customer_name(username, customer_id):
    return username or f"Khách hàng #{customer_id}"


def create_invoice(order_id):
    """Tạo hóa đơn cho đơn đã duyệt; gọi lại sẽ trả về hóa đơn hiện có."""
    db = get_db()
    try:
        order = db.execute(
            """
            SELECT o.id, o.total, o.status, o.customer_id,
                   u.username AS customer
              FROM orders AS o
              LEFT JOIN users AS u ON u.id = o.customer_id
             WHERE o.id = ?
            """,
            (order_id,),
        ).fetchone()

        if order is None:
            return {"ok": False, "error": "Không tìm thấy đơn hàng"}
        if order["status"] != "approved":
            return {"ok": False, "error": "Chỉ in được hóa đơn của đơn đã duyệt"}

        db.execute(
            "INSERT OR IGNORE INTO invoices (order_id, issued_at)"
            " VALUES (?, datetime('now', 'localtime'))",
            (order_id,),
        )
        invoice = db.execute(
            "SELECT id, issued_at FROM invoices WHERE order_id = ?",
            (order_id,),
        ).fetchone()

        items = db.execute(
            """
            SELECT COALESCE(p.name, ?) AS name, oi.quantity, oi.price
              FROM order_items AS oi
              LEFT JOIN products AS p ON p.id = oi.product_id
             WHERE oi.order_id = ?
            """,
            (MISSING_PRODUCT_NAME, order_id),
        ).fetchall()

        db.commit()
        return {
            "ok": True,
            "invoice": {
                "id": invoice["id"],
                "order_id": order_id,
                "issued_at": invoice["issued_at"],
                "customer": _customer_name(order["customer"], order["customer_id"]),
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
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def list_invoices(search="", date_from="", date_to=""):
    """Lấy hóa đơn đã duyệt, lọc theo từ khóa/ngày và trả kèm chi tiết mặt hàng."""
    db = get_db()
    try:
        clauses = ["o.status = 'approved'"]
        params = []

        search = (search or "").strip()
        if search:
            # Escape ký tự wildcard để tìm đúng chuỗi người dùng nhập.
            escaped = (
                search.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            clauses.append(
                "(CAST(i.id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR ('HD' || CAST(i.id AS TEXT)) LIKE ? ESCAPE '\\'"
                " OR CAST(i.order_id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR ('#' || CAST(i.order_id AS TEXT)) LIKE ? ESCAPE '\\'"
                " OR COALESCE(u.username, '') LIKE ? ESCAPE '\\')"
            )
            params.extend((pattern,) * 5)

        if date_from:
            clauses.append("date(i.issued_at) >= date(?)")
            params.append(date_from)
        if date_to:
            clauses.append("date(i.issued_at) <= date(?)")
            params.append(date_to)

        rows = db.execute(
            f"""
            SELECT i.id, i.issued_at, i.order_id,
                   o.total, o.customer_id, u.username AS customer,
                   COALESCE(p.name, ?) AS item_name,
                   oi.quantity AS item_quantity,
                   oi.price AS item_price
              FROM invoices AS i
              JOIN orders AS o ON o.id = i.order_id
              LEFT JOIN users AS u ON u.id = o.customer_id
              LEFT JOIN order_items AS oi ON oi.order_id = o.id
              LEFT JOIN products AS p ON p.id = oi.product_id
             WHERE {' AND '.join(clauses)}
             ORDER BY i.id DESC
            """,
            [MISSING_PRODUCT_NAME, *params],
        ).fetchall()

        invoices_by_id = {}
        for row in rows:
            invoice = invoices_by_id.get(row["id"])
            if invoice is None:
                invoice = {
                    "id": row["id"],
                    "order_id": row["order_id"],
                    "issued_at": row["issued_at"],
                    "customer": _customer_name(row["customer"], row["customer_id"]),
                    "total": row["total"],
                    "items": [],
                }
                invoices_by_id[row["id"]] = invoice

            if row["item_quantity"] is not None:
                invoice["items"].append(
                    {
                        "name": row["item_name"],
                        "quantity": row["item_quantity"],
                        "price": row["item_price"],
                    }
                )

        invoices = list(invoices_by_id.values())
        kpis = {
            "count": len(invoices),
            "revenue": sum((invoice["total"] or 0) for invoice in invoices),
            "all_count": db.execute(
                """
                SELECT COUNT(*)
                  FROM invoices AS i
                  JOIN orders AS o ON o.id = i.order_id
                 WHERE o.status = 'approved'
                """
            ).fetchone()[0],
        }
        return {"ok": True, "invoices": invoices, "kpis": kpis}
    finally:
        db.close()


def dashboard_stats(date_from="", date_to=""):
    """Tổng hợp KPI, doanh thu từng ngày, sản phẩm bán chạy và tồn kho thấp."""
    db = get_db()
    try:
        today = date.today()
        end = _parse_date(date_to) or today
        start = _parse_date(date_from) or (end - timedelta(days=6))

        if start > end:
            start, end = end, start
        if (end - start).days >= MAX_CHART_DAYS:
            start = end - timedelta(days=MAX_CHART_DAYS - 1)

        start_s, end_s = start.isoformat(), end.isoformat()

        # Truy vấn nhóm ngày đồng thời cung cấp tổng doanh thu trong kỳ.
        daily_rows = db.execute(
            """
            SELECT date(approved_at) AS day, SUM(total) AS revenue
              FROM orders
             WHERE status = 'approved'
               AND date(approved_at) BETWEEN date(?) AND date(?)
             GROUP BY date(approved_at)
             ORDER BY day
            """,
            (start_s, end_s),
        ).fetchall()
        daily_map = {row["day"]: (row["revenue"] or 0) for row in daily_rows}
        revenue = sum(daily_map.values())

        kpi_row = db.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM orders
                  WHERE date(created_at) BETWEEN date(?) AND date(?)) AS orders_count,
                (SELECT COUNT(*) FROM orders
                  WHERE status = 'approved'
                    AND date(created_at) BETWEEN date(?) AND date(?)) AS approved_count,
                (SELECT COUNT(*) FROM orders
                  WHERE status = 'cancelled'
                    AND date(created_at) BETWEEN date(?) AND date(?)) AS cancelled_count,
                (SELECT COUNT(*) FROM orders WHERE status = 'pending') AS pending_count,
                (SELECT COUNT(*) FROM users WHERE role = 'customer') AS customer_count
            """,
            (start_s, end_s) * 3,
        ).fetchone()

        revenue_by_day = []
        current_day = start
        while current_day <= end:
            day_key = current_day.isoformat()
            revenue_by_day.append(
                {"date": day_key, "revenue": daily_map.get(day_key, 0)}
            )
            current_day += timedelta(days=1)

        top_products = [
            dict(row)
            for row in db.execute(
                """
                SELECT p.id, p.name,
                       SUM(oi.quantity) AS quantity,
                       SUM(oi.quantity * oi.price) AS revenue
                  FROM order_items AS oi
                  JOIN orders AS o ON o.id = oi.order_id
                  JOIN products AS p ON p.id = oi.product_id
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
                SELECT id, name, stock
                  FROM products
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
            "kpis": {
                "revenue": revenue,
                "orders": kpi_row["orders_count"],
                "approved": kpi_row["approved_count"],
                "cancelled": kpi_row["cancelled_count"],
                "pending": kpi_row["pending_count"],
                "customers": kpi_row["customer_count"],
            },
            "revenue_by_day": revenue_by_day,
            "top_products": top_products,
            "low_stock": low_stock,
            "low_stock_threshold": LOW_STOCK_THRESHOLD,
        }
    finally:
        db.close()
