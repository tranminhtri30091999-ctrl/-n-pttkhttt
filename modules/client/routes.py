import sqlite3

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for

from database.db_helper import get_db
from modules.client import services
from modules.order import services as order_services

client_bp = Blueprint("client", __name__)


def _parse_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _get_json_dict():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def login_required(view):
    from functools import wraps

    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id or services.get_user_status(user_id) != "active":
            session.clear()
            next_url = request.full_path if request.query_string else request.path
            return redirect(url_for("client.login_page", next=next_url))
        return view(*args, **kwargs)

    return wrapped


def api_login_required(view):
    from functools import wraps

    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"ok": False, "error": "Authentication required"}), 401
        status = services.get_user_status(user_id)
        if status == "locked":
            session.clear()
            return jsonify({"ok": False, "error": "Tài khoản đã bị khóa"}), 403
        if status != "active":
            session.clear()
            return jsonify({"ok": False, "error": "Authentication required"}), 401
        return view(*args, **kwargs)

    return wrapped


def customer_required(view):
    from functools import wraps

    @wraps(view)
    @api_login_required
    def wrapped(*args, **kwargs):
        if session.get("role") != "customer":
            return jsonify({"ok": False, "error": "Chỉ khách hàng mới có thể thao tác với đơn hàng"}), 403
        return view(*args, **kwargs)

    return wrapped


@client_bp.route("/")
def home():
    return redirect("/client/index.html")


@client_bp.route("/client/index.html")
def index_page():
    result = services.list_products()
    return render_template("client/index.html", products=result["products"][:3])


@client_bp.route("/client/storeproduct.html")
def storeproduct_page():
    filters = {
        "q": request.args.get("q", ""),
        "min_price": request.args.get("min_price", ""),
        "max_price": request.args.get("max_price", ""),
        "category": request.args.get("category", ""),
    }
    result = services.list_products(
        search=filters["q"],
        min_price=filters["min_price"],
        max_price=filters["max_price"],
    )
    db = get_db()
    try:
        categories = [
            row[0]
            for row in db.execute(
                "SELECT DISTINCT category FROM products "
                "WHERE category IS NOT NULL AND TRIM(category) <> '' "
                "ORDER BY category COLLATE NOCASE"
            ).fetchall()
        ]
    finally:
        db.close()
    products = result["products"]
    if filters["category"]:
        products = [p for p in products if p.get("category") == filters["category"]]
    return render_template(
        "client/storeproduct.html",
        products=products,
        filters=filters,
        categories=categories,
    )


@client_bp.route("/client/product/<int:product_id>")
def product_page(product_id):
    db = get_db()
    try:
        product = db.execute(
            "SELECT id, name, price, stock, description, image_url, category "
            "FROM products WHERE id = ?",
            (product_id,),
        ).fetchone()
    finally:
        db.close()
    if product is None:
        return render_template("client/product.html", product=None), 404
    return render_template("client/product.html", product=dict(product))


@client_bp.route("/client/orders.html")
def orders_page():
    return render_template("client/orders.html")


@client_bp.route("/client/checkout.html")
@login_required
def checkout_page():
    return render_template("client/checkout.html")


@client_bp.route("/client/api/cart", methods=["GET"])
@api_login_required
def get_cart():
    return jsonify({"ok": True, **services.get_cart_items(dict(session.get("cart") or {}))})


@client_bp.route("/client/api/cart", methods=["POST"])
@api_login_required
def add_to_cart():
    data = _get_json_dict()
    product_id = _parse_int(data.get("product_id"))
    quantity = _parse_int(data.get("quantity", 1))
    if product_id is None or product_id <= 0 or quantity is None:
        return jsonify({"ok": False, "error": "Dữ liệu không hợp lệ"}), 400
    cart, error = services.add_to_cart(dict(session.get("cart") or {}), product_id, quantity)
    if error:
        return jsonify({"ok": False, "error": error}), 400
    session["cart"] = cart
    summary = services.get_cart_items(cart)
    return jsonify({"ok": True, "count": summary["count"], "subtotal": summary["subtotal"]})


@client_bp.route("/client/api/cart/<int:product_id>", methods=["PUT"])
@api_login_required
def set_cart_quantity(product_id):
    quantity = _parse_int(_get_json_dict().get("quantity", 0))
    if quantity is None:
        return jsonify({"ok": False, "error": "Số lượng không hợp lệ"}), 400
    cart, error = services.set_cart_quantity(dict(session.get("cart") or {}), product_id, quantity)
    session["cart"] = cart
    if error:
        return jsonify({"ok": False, "error": error}), 400
    return jsonify({"ok": True, **services.get_cart_items(cart)})


@client_bp.route("/client/api/cart/<int:product_id>", methods=["DELETE"])
@api_login_required
def remove_from_cart(product_id):
    session["cart"] = services.remove_from_cart(dict(session.get("cart") or {}), product_id)
    return jsonify({"ok": True, **services.get_cart_items(session["cart"])})


@client_bp.route("/client/api/orders", methods=["POST"])
@customer_required
def create_order():
    data = _get_json_dict()
    result, remaining = order_services.create_reserved_order(
        session["user_id"],
        dict(session.get("cart") or {}),
        data.get("name"),
        data.get("phone"),
        data.get("address"),
    )
    if result["ok"]:
        session["cart"] = remaining
        return jsonify(result)
    return jsonify(result), 400


@client_bp.route("/client/api/orders", methods=["GET"])
@customer_required
def customer_orders():
    db = get_db()
    try:
        orders = db.execute(
            """SELECT id, status, total, created_at, receiver_name,
                      receiver_phone, receiver_address
                 FROM orders WHERE customer_id = ? ORDER BY id DESC""",
            (session["user_id"],),
        ).fetchall()
        payload = []
        for order in orders:
            items = db.execute(
                """SELECT oi.product_id, COALESCE(p.name, 'Sản phẩm đã ngừng kinh doanh') AS name,
                          oi.quantity, oi.price
                     FROM order_items oi LEFT JOIN products p ON p.id = oi.product_id
                    WHERE oi.order_id = ? ORDER BY oi.id""",
                (order["id"],),
            ).fetchall()
            payload.append({
                "id": order["id"], "status": order["status"], "total": order["total"],
                "created_at": order["created_at"], "receiver_name": order["receiver_name"],
                "receiver_phone": order["receiver_phone"],
                "receiver_address": order["receiver_address"],
                "items": [dict(item) for item in items],
            })
        return jsonify({"ok": True, "orders": payload})
    finally:
        db.close()


@client_bp.route("/client/api/orders/<int:order_id>/cancel", methods=["POST"])
@customer_required
def customer_cancel_order(order_id):
    result = order_services.cancel_order(order_id, customer_id=session["user_id"])
    status = 200 if result.get("ok") else (404 if "Không tìm thấy" in result.get("error", "") else 409)
    return jsonify(result), status


@client_bp.route("/client/login.html")
def login_page():
    return render_template("client/login.html")


@client_bp.route("/client/register.html")
def register_page():
    return render_template("client/register.html")
