def transition_order_status(db, order_id, target_status, customer_id=None):
    """Atomically transition order; inventory is reserved on order placement."""
    if target_status not in {"approved", "cancelled"}:
        raise ValueError("Unsupported order status")

    db.execute("BEGIN IMMEDIATE")
    query = "SELECT id, status, stock_reserved FROM orders WHERE id = ?"
    params = [order_id]
    if customer_id is not None:
        query += " AND customer_id = ?"
        params.append(customer_id)
    order = db.execute(query, params).fetchone()

    if order is None:
        db.rollback()
        return None, "not_found"

    current_status = order["status"]
    reserved = bool(order["stock_reserved"])
    if customer_id is not None and (target_status != "cancelled" or current_status != "pending"):
        db.rollback()
        return None, "invalid_transition"
    if target_status == "approved" and current_status != "pending":
        db.rollback()
        return None, "invalid_transition"
    if target_status == "cancelled" and current_status not in {"pending", "approved"}:
        db.rollback()
        return None, "invalid_transition"

    # Backward compatibility: old pending orders did not reserve stock. Reserve when approved.
    if target_status == "approved" and not reserved:
        items = db.execute(
            "SELECT oi.product_id, oi.quantity, p.stock FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = ?",
            (order_id,),
        ).fetchall()
        for item in items:
            if item["stock"] < item["quantity"]:
                db.rollback()
                return None, "insufficient_stock"
        for item in items:
            cursor = db.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
                (item["quantity"], item["product_id"], item["quantity"]),
            )
            if cursor.rowcount != 1:
                db.rollback()
                return None, "insufficient_stock"
        reserved = True

    # Pending orders created by the old workflow were not reserved. Approved old orders were.
    if target_status == "cancelled" and (reserved or current_status == "approved"):
        items = db.execute(
            "SELECT product_id, quantity FROM order_items WHERE order_id = ?",
            (order_id,),
        ).fetchall()
        for item in items:
            cursor = db.execute(
                "UPDATE products SET stock = stock + ? WHERE id = ?",
                (item["quantity"], item["product_id"]),
            )
            if cursor.rowcount != 1:
                db.rollback()
                return None, "product_missing"

    db.execute(
        "UPDATE orders SET status = ?, stock_reserved = ? WHERE id = ?",
        (target_status, 1 if reserved else 0, order_id),
    )
    if db.execute("SELECT changes()").fetchone()[0] != 1:
        db.rollback()
        return None, "invalid_transition"
    db.commit()
    return {"id": order_id, "status": target_status}, None
