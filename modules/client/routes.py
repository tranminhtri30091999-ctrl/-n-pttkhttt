from functools import wraps

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for

from modules.client import services

client_bp = Blueprint("client", __name__)


def _parse_int(value):
    """Chuyển sang int nếu không phải bool; trả None nếu không hợp lệ."""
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
    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id or services.get_user_status(user_id) != "active":
            session.clear()
            # Ghi lại trang cần tới để đăng nhập xong quay lại.
            next_url = request.full_path if request.query_string else request.path
            return redirect(url_for("client.login_page", next=next_url))
        return view(*args, **kwargs)

    return wrapped


def api_login_required(view):
    """Bản JSON của login_required: trả 401/403 thay vì redirect (cho fetch)."""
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


@client_bp.route("/")
def home():
    return redirect("/client/index.html")


@client_bp.route("/client/index.html")
def index_page():
    result = services.list_products()
    featured = result["products"][:3]
    return render_template("client/index.html", products=featured)


@client_bp.route("/client/storeproduct.html")
def storeproduct_page():
    # Trang danh mục: hiển thị sản phẩm còn tồn kho, lọc theo form GET.
    filters = {
        "q": request.args.get("q", ""),
        "min_price": request.args.get("min_price", ""),
        "max_price": request.args.get("max_price", ""),
    }
    result = services.list_products(
        search=filters["q"],
        min_price=filters["min_price"],
        max_price=filters["max_price"],
    )
    return render_template(
        "client/storeproduct.html",
        products=result["products"],
        filters=filters,
    )


@client_bp.route("/client/checkout.html")
@login_required
def checkout_page():
    return render_template("client/checkout.html")


# ---------- Giỏ hàng & đặt hàng (JSON cho fetch) ----------


@client_bp.route("/client/api/cart", methods=["GET"])
@api_login_required
def get_cart():
    summary = services.get_cart_items(dict(session.get("cart") or {}))
    return jsonify({"ok": True, **summary})


@client_bp.route("/client/api/cart", methods=["POST"])
@api_login_required
def add_to_cart():
    data = _get_json_dict()
    product_id = _parse_int(data.get("product_id"))
    raw_qty = data.get("quantity", 1)
    quantity = _parse_int(raw_qty)
    if product_id is None or product_id <= 0 or quantity is None:
        return jsonify({"ok": False, "error": "Dữ liệu không hợp lệ"}), 400

    cart = dict(session.get("cart") or {})
    cart, error = services.add_to_cart(cart, product_id, quantity)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    session["cart"] = cart  # Ghi lại session (Flask không theo dõi biến lồng nhau).
    summary = services.get_cart_items(cart)
    return jsonify(
        {"ok": True, "count": summary["count"], "subtotal": summary["subtotal"]}
    )


@client_bp.route("/client/api/cart/<int:product_id>", methods=["PUT"])
@api_login_required
def set_cart_quantity(product_id):
    data = _get_json_dict()
    quantity = _parse_int(data.get("quantity", 0))
    if quantity is None:
        return jsonify({"ok": False, "error": "Số lượng không hợp lệ"}), 400

    cart = dict(session.get("cart") or {})
    cart, error = services.set_cart_quantity(cart, product_id, quantity)
    session["cart"] = cart
    if error:
        return jsonify({"ok": False, "error": error}), 400
    return jsonify({"ok": True, **services.get_cart_items(cart)})


@client_bp.route("/client/api/cart/<int:product_id>", methods=["DELETE"])
@api_login_required
def remove_from_cart(product_id):
    cart = dict(session.get("cart") or {})
    session["cart"] = services.remove_from_cart(cart, product_id)
    return jsonify({"ok": True, **services.get_cart_items(session["cart"])})


@client_bp.route("/client/api/orders", methods=["POST"])
@api_login_required
def create_order():
    data = _get_json_dict()
    cart = dict(session.get("cart") or {})
    result, remaining = services.create_order(
        session["user_id"],
        cart,
        data.get("name"),
        data.get("phone"),
        data.get("address"),
    )
    if result["ok"]:
        session["cart"] = remaining  # Đặt thành công: làm rỗng giỏ.
        return jsonify(result)
    return jsonify(result), 400


@client_bp.route("/client/login.html")
def login_page():
    return render_template("client/login.html")


@client_bp.route("/client/register.html")
def register_page():
    return render_template("client/register.html")
