"""Nghiệp vụ hóa đơn và báo cáo doanh thu."""

from datetime import date, timedelta

from database.db_helper import get_db
from modules.products.services import LOW_STOCK_THRESHOLD

MAX_CHART_DAYS = 366
MISSING_PRODUCT_NAME = "Sản phẩm đã ngừng kinh doanh"


def _parse_date(value):
    """Chuyển YYYY-MM-DD thành date; trả None nếu rỗng hoặc không hợp lệ."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Ngày phải có định dạng YYYY-MM-DD hợp lệ") from exc
    if parsed.isoformat() != value:
        raise ValueError("Ngày phải có định dạng YYYY-MM-DD hợp lệ")
    return parsed


def _date_range(date_from="", date_to="", default_days=6):
    """Chuẩn hóa khoảng ngày và từ chối khoảng ngày không hợp lệ."""
    start = _parse_date(date_from)
    end = _parse_date(date_to)
    if start and end and start > end:
        raise ValueError("Ngày bắt đầu không được sau ngày kết thúc")
    end = end or date.today()
    start = start or (end - timedelta(days=default_days))
    if (end - start).days >= MAX_CHART_DAYS:
        raise ValueError(f"Khoảng báo cáo tối đa là {MAX_CHART_DAYS} ngày")
    return start, end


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
    """Lấy hóa đơn đã phát hành cùng chi tiết mặt hàng và KPI theo bộ lọc."""
    start = _parse_date(date_from)
    end = _parse_date(date_to)
    if start and end and start > end:
        raise ValueError("Ngày bắt đầu không được sau ngày kết thúc")

    db = get_db()
    try:
        clauses = ["o.status = 'approved'"]
        params = []
        search = (search or "").strip()[:120]
        if search:
            escaped = (search.replace("\\", "\\\\")
                       .replace("%", "\\%").replace("_", "\\_"))
            pattern = f"%{escaped}%"
            clauses.append(
                "(CAST(i.id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR ('HD' || CAST(i.id AS TEXT)) LIKE ? ESCAPE '\\'"
                " OR CAST(i.order_id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR ('#' || CAST(i.order_id AS TEXT)) LIKE ? ESCAPE '\\'"
                " OR COALESCE(u.username, '') LIKE ? ESCAPE '\\')"
            )
            params.extend((pattern,) * 5)
        if start:
            clauses.append("date(i.issued_at) >= date(?)")
            params.append(start.isoformat())
        if end:
            clauses.append("date(i.issued_at) <= date(?)")
            params.append(end.isoformat())

        rows = db.execute(
            f"""
            SELECT i.id, i.issued_at, i.order_id, o.total, o.customer_id,
                   u.username AS customer, o.receiver_name, o.receiver_phone,
                   o.receiver_address, COALESCE(p.name, ?) AS item_name,
                   oi.quantity AS item_quantity, oi.price AS item_price
              FROM invoices AS i
              JOIN orders AS o ON o.id = i.order_id
              LEFT JOIN users AS u ON u.id = o.customer_id
              LEFT JOIN order_items AS oi ON oi.order_id = o.id
              LEFT JOIN products AS p ON p.id = oi.product_id
             WHERE {' AND '.join(clauses)}
             ORDER BY datetime(i.issued_at) DESC, i.id DESC
            """,
            [MISSING_PRODUCT_NAME, *params],
        ).fetchall()

        invoices_by_id = {}
        for row in rows:
            invoice = invoices_by_id.get(row["id"])
            if invoice is None:
                invoice = {
                    "id": row["id"], "order_id": row["order_id"],
                    "issued_at": row["issued_at"],
                    "customer": _customer_name(row["customer"], row["customer_id"]),
                    "receiver_name": row["receiver_name"],
                    "receiver_phone": row["receiver_phone"],
                    "receiver_address": row["receiver_address"],
                    "total": row["total"] or 0, "items": [],
                }
                invoices_by_id[row["id"]] = invoice
            if row["item_quantity"] is not None:
                invoice["items"].append({
                    "name": row["item_name"], "quantity": row["item_quantity"],
                    "price": row["item_price"],
                    "line_total": (row["item_price"] or 0) * row["item_quantity"],
                })

        invoices = list(invoices_by_id.values())
        kpis = {
            "count": len(invoices),
            "revenue": sum((invoice["total"] or 0) for invoice in invoices),
            "all_count": db.execute(
                "SELECT COUNT(*) FROM invoices i JOIN orders o ON o.id=i.order_id "
                "WHERE o.status='approved'"
            ).fetchone()[0],
            "items": sum(len(invoice["items"]) for invoice in invoices),
        }
        return {"ok": True, "invoices": invoices, "kpis": kpis}
    finally:
        db.close()


def invoice_detail(invoice_id):
    """Trả một hóa đơn cùng thông tin người nhận và từng dòng hàng."""
    db = get_db()
    try:
        row = db.execute(
            """SELECT i.id, i.order_id, i.issued_at, o.total, o.customer_id,
                      u.username AS customer, o.receiver_name, o.receiver_phone,
                      o.receiver_address
                 FROM invoices i JOIN orders o ON o.id=i.order_id
                 LEFT JOIN users u ON u.id=o.customer_id
                WHERE i.id=? AND o.status='approved'""",
            (invoice_id,),
        ).fetchone()
        if row is None:
            return {"ok": False, "error": "Không tìm thấy hóa đơn đã phát hành"}
        items = db.execute(
            """SELECT COALESCE(p.name, ?) AS name, oi.quantity, oi.price
                 FROM order_items oi LEFT JOIN products p ON p.id=oi.product_id
                WHERE oi.order_id=? ORDER BY oi.id""",
            (MISSING_PRODUCT_NAME, row["order_id"]),
        ).fetchall()
        return {"ok": True, "invoice": {
            "id": row["id"], "order_id": row["order_id"],
            "issued_at": row["issued_at"],
            "customer": _customer_name(row["customer"], row["customer_id"]),
            "receiver_name": row["receiver_name"],
            "receiver_phone": row["receiver_phone"],
            "receiver_address": row["receiver_address"],
            "total": row["total"] or 0,
            "items": [{"name": item["name"], "quantity": item["quantity"],
                       "price": item["price"],
                       "line_total": (item["price"] or 0) * item["quantity"]}
                      for item in items],
        }}
    finally:
        db.close()


def dashboard_stats(date_from="", date_to=""):
    """Báo cáo kỳ hiện tại, kỳ so sánh, trạng thái đơn, khách và tồn kho."""
    start, end = _date_range(date_from, date_to)
    period_days = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=period_days - 1)
    start_s, end_s = start.isoformat(), end.isoformat()
    prev_start_s, prev_end_s = previous_start.isoformat(), previous_end.isoformat()

    db = get_db()
    try:
        daily_rows = db.execute(
            """SELECT date(approved_at) AS day, SUM(total) AS revenue
                 FROM orders WHERE status='approved'
                   AND date(approved_at) BETWEEN date(?) AND date(?)
                GROUP BY date(approved_at) ORDER BY day""",
            (start_s, end_s),
        ).fetchall()
        daily_map = {row["day"]: (row["revenue"] or 0) for row in daily_rows}
        revenue = sum(daily_map.values())

        previous_revenue = db.execute(
            """SELECT COALESCE(SUM(total), 0) FROM orders
                WHERE status='approved'
                  AND date(approved_at) BETWEEN date(?) AND date(?)""",
            (prev_start_s, prev_end_s),
        ).fetchone()[0] or 0
        approved_count = db.execute(
            """SELECT COUNT(*) FROM orders WHERE status='approved'
                 AND date(approved_at) BETWEEN date(?) AND date(?)""",
            (start_s, end_s),
        ).fetchone()[0]
        kpi_row = db.execute(
            """SELECT
                (SELECT COUNT(*) FROM orders WHERE date(created_at) BETWEEN date(?) AND date(?)) AS orders_count,
                (SELECT COUNT(*) FROM orders WHERE status='approved' AND date(created_at) BETWEEN date(?) AND date(?)) AS approved_count,
                (SELECT COUNT(*) FROM orders WHERE status='cancelled' AND date(created_at) BETWEEN date(?) AND date(?)) AS cancelled_count,
                (SELECT COUNT(*) FROM orders WHERE status='pending' AND date(created_at) BETWEEN date(?) AND date(?)) AS pending_count,
                (SELECT COUNT(DISTINCT customer_id) FROM orders WHERE date(created_at) BETWEEN date(?) AND date(?)) AS customers_count,
                (SELECT COUNT(*) FROM invoices WHERE date(issued_at) BETWEEN date(?) AND date(?)) AS invoices_count""",
            (start_s, end_s) * 6,
        ).fetchone()

        revenue_by_day = []
        current_day = start
        while current_day <= end:
            key = current_day.isoformat()
            revenue_by_day.append({"date": key, "revenue": daily_map.get(key, 0)})
            current_day += timedelta(days=1)

        top_products = [dict(row) for row in db.execute(
            """SELECT p.id, p.name, SUM(oi.quantity) AS quantity,
                      SUM(oi.quantity * oi.price) AS revenue
                 FROM order_items oi JOIN orders o ON o.id=oi.order_id
                 JOIN products p ON p.id=oi.product_id
                WHERE o.status='approved'
                  AND date(o.approved_at) BETWEEN date(?) AND date(?)
                GROUP BY p.id, p.name
                ORDER BY quantity DESC, revenue DESC LIMIT 10""",
            (start_s, end_s),
        ).fetchall()]

        top_customers = [dict(row) for row in db.execute(
            """SELECT u.id, u.username, COUNT(o.id) AS orders,
                      COALESCE(SUM(o.total), 0) AS revenue
                 FROM orders o JOIN users u ON u.id=o.customer_id
                WHERE o.status='approved'
                  AND date(o.approved_at) BETWEEN date(?) AND date(?)
                GROUP BY u.id, u.username
                ORDER BY revenue DESC, orders DESC LIMIT 10""",
            (start_s, end_s),
        ).fetchall()]

        low_stock = [dict(row) for row in db.execute(
            "SELECT id, name, stock FROM products WHERE stock <= ? "
            "ORDER BY stock ASC, name LIMIT 20", (LOW_STOCK_THRESHOLD,),
        ).fetchall()]

        status_rows = db.execute(
            """SELECT status, COUNT(*) AS count FROM orders
                WHERE date(created_at) BETWEEN date(?) AND date(?)
                GROUP BY status""", (start_s, end_s),
        ).fetchall()
        order_status = {"pending": 0, "approved": 0, "cancelled": 0}
        for row in status_rows:
            order_status[row["status"]] = row["count"]

        growth = None if not previous_revenue else ((revenue - previous_revenue) / previous_revenue) * 100
        return {
            "ok": True,
            "range": {"from": start_s, "to": end_s,
                      "previous_from": prev_start_s, "previous_to": prev_end_s},
            "kpis": {
                "revenue": revenue, "previous_revenue": previous_revenue,
                "revenue_growth_percent": growth,
                "orders": kpi_row["orders_count"],
                "approved": kpi_row["approved_count"],
                "cancelled": kpi_row["cancelled_count"],
                "pending": kpi_row["pending_count"],
                "customers": kpi_row["customers_count"],
                "invoices": kpi_row["invoices_count"],
                "average_order_value": (revenue / approved_count) if approved_count else 0,
            },
            "order_status": order_status,
            "revenue_by_day": revenue_by_day,
            "top_products": top_products,
            "top_customers": top_customers,
            "low_stock": low_stock,
            "low_stock_threshold": LOW_STOCK_THRESHOLD,
        }
    finally:
        db.close()

