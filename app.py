"""
app.py
------
Farmer Consumer Interaction (FCI) - Real-Time Edition

A simple Flask + MySQL web app that lets farmers list produce and
consumers browse/buy directly from them - now upgraded with real-time
features powered by Flask-SocketIO (WebSockets):

  1. Live product feed   - a new product a farmer adds appears instantly
                            on every open "Browse Products" / Home page,
                            with no refresh needed.
  2. Live farmer/consumer chat - a consumer can message a farmer about a
                            product and get replies instantly (per-product
                            chat room), instead of only seeing a phone
                            number.
  3. Online/offline presence - farmers show a green "Online" dot when
                            connected, so consumers know they're likely
                            to get a quick reply.
  4. Live notifications  - a bell icon badge updates instantly when a
                            new chat message arrives, even on other pages.

Run with:  python app.py   (NOT `flask run`, because Socket.IO needs its
own runner to set up the WebSocket-capable server).
"""

import csv
import io
import os
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify, abort, Response
)
from flask_socketio import SocketIO, join_room, emit
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

from database import (get_connection, init_db, ensure_schema, ensure_admin, database_ready,
                      DEFAULT_ADMIN_EMAIL, DEFAULT_ADMIN_PASSWORD)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "images")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "fci-dev-secret-change-this-in-production")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload limit

# threading mode needs no extra dependency (no eventlet/gevent required)
socketio = SocketIO(app, async_mode="threading", cors_allowed_origins="*")

# In-memory map of who is actively connected, keyed by "<role>_<id>" -> set of socket ids.
# (Kept in memory because presence is inherently ephemeral/real-time; the
# is_online flag in the DB is kept in sync so page loads reflect it too.)
online_sockets = {}

# Shop constants -------------------------------------------------------------
CATEGORIES = [("Vegetables", "🥕"), ("Fruits", "🍎"), ("Grains", "🌾"),
              ("Dairy", "🥛"), ("Spices", "🌶️"), ("Other", "🧺")]
ORDER_STEPS = ["Placed", "Packed", "Shipped", "Delivered"]   # normal progression
ALL_STATUSES = ORDER_STEPS + ["Cancelled"]


# ============================================================
# Helpers
# ============================================================

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def login_required(role):
    """Decorator: redirects to login if the session doesn't match the required role."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if session.get("role") != role:
                flash("Please login to continue.", "error")
                return redirect(url_for("login", role=role))
            return view_func(*args, **kwargs)
        return wrapped
    return decorator


def admin_required(view_func):
    """Admin-only pages. POST actions must also carry the session's CSRF token."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if session.get("role") != "admin":
            flash("Please login as admin to continue.", "error")
            return redirect(url_for("admin_login"))
        if request.method == "POST":
            sent = request.form.get("csrf", "").encode()
            if not secrets.compare_digest(sent, session.get("csrf", "").encode()):
                abort(400)
        return view_func(*args, **kwargs)
    return wrapped


def admin_notify(text, link=None):
    """Live alert for any admin currently signed in (toast + dashboard banner)."""
    socketio.emit("admin_event", {"text": text, "link": link}, room="admin")


def _user_table(role):
    return ("farmers", "farmer_id") if role == "farmer" else ("consumers", "consumer_id")


@app.before_request
def enforce_active_account():
    """A blocked or deleted farmer/consumer is signed out on their next request."""
    if request.endpoint in (None, "static") or request.path.startswith("/socket.io"):
        return None
    role = session.get("role")
    if role in ("farmer", "consumer"):
        table, id_col = _user_table(role)
        conn = get_connection()
        row = conn.execute(f"SELECT is_active FROM {table} WHERE {id_col}=?", (session.get(f"{role}_id"),)).fetchone()
        conn.close()
        if not row or not row["is_active"]:
            session.clear()
            flash("Your account is no longer active. Please contact support.", "error")
            return redirect(url_for("login", role=role))
    return None


def current_user():
    """Returns (role, id, name) for whoever is logged in, or (None, None, None)."""
    role = session.get("role")
    if role == "admin":
        return role, session.get("admin_id"), session.get("admin_name")
    if role == "farmer":
        return role, session.get("farmer_id"), session.get("farmer_name")
    if role == "consumer":
        return role, session.get("consumer_id"), session.get("consumer_name")
    return None, None, None


def unread_notification_count(role, user_id):
    if role not in ("farmer", "consumer") or not user_id:
        return 0
    conn = get_connection()
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM notifications WHERE recipient_role=? AND recipient_id=? AND is_read=0",
        (role, user_id),
    ).fetchone()
    conn.close()
    return row["c"]


def _cart_count(consumer_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT COALESCE(SUM(quantity), 0) AS c FROM cart_items WHERE consumer_id=?", (consumer_id,)
    ).fetchone()
    conn.close()
    return int(row["c"])


def _safe_next(url):
    """Only allow redirects back to a local path (prevents open-redirect)."""
    if url and url.startswith("/") and not url.startswith("//"):
        return url
    return None


def _admin_unread_messages():
    conn = get_connection()
    n = conn.execute("SELECT COUNT(*) AS c FROM contact_messages WHERE is_read=0").fetchone()["c"]
    conn.close()
    return n


@app.context_processor
def inject_globals():
    """Makes role/id/name/unread-count available to every template automatically."""
    role, user_id, name = current_user()
    return {
        "current_role": role,
        "current_user_id": user_id,
        "current_user_name": name,
        "unread_count": unread_notification_count(role, user_id),
        "cart_count": _cart_count(user_id) if role == "consumer" else 0,
        "CATEGORIES": CATEGORIES,
        "csrf_token": session.get("csrf", ""),
        "admin_unread_msgs": _admin_unread_messages() if role == "admin" else 0,
    }


def create_notification(recipient_role, recipient_id, title, body, link):
    """Inserts a notification row AND pushes it live over Socket.IO if the user is online."""
    conn = get_connection()
    cur = conn.execute(
        "INSERT INTO notifications (recipient_role, recipient_id, title, body, link) VALUES (?, ?, ?, ?, ?)",
        (recipient_role, recipient_id, title, body, link),
    )
    conn.commit()
    notif_id = cur.lastrowid
    conn.close()

    socketio.emit(
        "new_notification",
        {"id": notif_id, "title": title, "body": body, "link": link},
        room=f"{recipient_role}_{recipient_id}",
    )


# ============================================================
# Public pages
# ============================================================

@app.route("/")
def index():
    base = """SELECT p.*, f.name AS farmer_name, f.is_online AS farmer_online
              FROM products p JOIN farmers f ON p.farmer_id = f.farmer_id """
    conn = get_connection()
    featured = conn.execute(base + "WHERE f.is_active = 1 ORDER BY p.created_at DESC LIMIT 10").fetchall()
    deals = conn.execute(base + "WHERE f.is_active = 1 AND p.price <= 50 AND p.quantity > 0 ORDER BY p.price ASC LIMIT 5").fetchall()
    stats = conn.execute(
        "SELECT (SELECT COUNT(*) FROM farmers) AS farmers, (SELECT COUNT(*) FROM products) AS products"
    ).fetchone()
    conn.close()
    return render_template("index.html", featured=featured, deals=deals, stats=stats)


@app.route("/register", methods=["GET", "POST"])
def register():
    role = request.args.get("role", "farmer")
    if role not in ("farmer", "consumer"):
        role = "farmer"

    if request.method == "POST":
        role = request.form.get("role", role)
        name = request.form.get("name", "").strip()
        mobile = request.form.get("mobile", "").strip()
        email = request.form.get("email", "").strip().lower()
        address = request.form.get("address", "").strip()
        password = request.form.get("password", "")

        if not name or not email or not password:
            flash("Please fill in all required fields.", "error")
            return render_template("register.html", role=role)

        table = "farmers" if role == "farmer" else "consumers"
        id_col = "farmer_id" if role == "farmer" else "consumer_id"

        conn = get_connection()
        existing = conn.execute(f"SELECT {id_col} FROM {table} WHERE email=?", (email,)).fetchone()
        if existing:
            conn.close()
            flash("An account with this email already exists.", "error")
            return render_template("register.html", role=role)

        conn.execute(
            f"""INSERT INTO {table} (name, mobile, email, address, password_hash)
                VALUES (?, ?, ?, ?, ?)""",
            (name, mobile, email, address, generate_password_hash(password)),
        )
        conn.commit()
        conn.close()

        admin_notify(f"New {role} registered: {name}", url_for("admin_users", kind=role + "s"))
        flash("Registration successful! Please login below.", "success")
        return redirect(url_for("login", role=role))

    return render_template("register.html", role=role)


@app.route("/login", methods=["GET", "POST"])
def login():
    role = request.args.get("role", "farmer")
    if role not in ("farmer", "consumer"):
        role = "farmer"

    if request.method == "POST":
        role = request.form.get("role", role)
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        table = "farmers" if role == "farmer" else "consumers"
        id_col = "farmer_id" if role == "farmer" else "consumer_id"

        conn = get_connection()
        user = conn.execute(f"SELECT * FROM {table} WHERE email=?", (email,)).fetchone()

        if user and check_password_hash(user["password_hash"], password) and not user["is_active"]:
            conn.close()
            flash("Your account has been blocked by the administrator. Please contact support.", "error")
            return render_template("login.html", role=role)

        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["role"] = role
            if role == "farmer":
                session["farmer_id"] = user[id_col]
                session["farmer_name"] = user["name"]
            else:
                session["consumer_id"] = user[id_col]
                session["consumer_name"] = user["name"]

            conn.execute(f"UPDATE {table} SET is_online=1 WHERE {id_col}=?", (user[id_col],))
            conn.commit()
            conn.close()
            return redirect(url_for("farmer_dashboard" if role == "farmer" else "consumer_dashboard"))

        conn.close()
        flash("Invalid email or password.", "error")
        return render_template("login.html", role=role)

    return render_template("login.html", role=role)


@app.route("/logout")
def logout():
    role, user_id, _ = current_user()
    if role in ("farmer", "consumer") and user_id:
        table = "farmers" if role == "farmer" else "consumers"
        id_col = "farmer_id" if role == "farmer" else "consumer_id"
        conn = get_connection()
        conn.execute(
            f"UPDATE {table} SET is_online=0, last_seen=CURRENT_TIMESTAMP WHERE {id_col}=?",
            (user_id,),
        )
        conn.commit()
        conn.close()
        socketio.emit("presence_update", {"role": role, "id": user_id, "online": False})
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


# ============================================================
# Farmer area
# ============================================================

@app.route("/farmer/dashboard")
@login_required("farmer")
def farmer_dashboard():
    conn = get_connection()
    products = conn.execute(
        "SELECT * FROM products WHERE farmer_id=? ORDER BY created_at DESC",
        (session["farmer_id"],),
    ).fetchall()
    conn.close()
    return render_template("farmer_dashboard.html", products=products)


@app.route("/farmer/add-product", methods=["GET", "POST"])
@login_required("farmer")
def add_product():
    if request.method == "POST":
        name = request.form.get("productName", "").strip()
        category = request.form.get("category", "").strip()
        price = request.form.get("price", "0")
        quantity = request.form.get("quantity", "0")
        description = request.form.get("description", "").strip()

        image_path = _save_uploaded_image(request.files.get("productImage"))

        conn = get_connection()
        cur = conn.execute(
            """INSERT INTO products (farmer_id, product_name, category, price, quantity, description, image_path)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (session["farmer_id"], name, category, float(price or 0), int(quantity or 0), description, image_path),
        )
        conn.commit()
        product_id = cur.lastrowid
        conn.close()

        # ---- Real-time push: broadcast the new product to everyone
        # currently viewing the home page or product listing (the
        # "live_products" Socket.IO room), so it appears without a refresh.
        socketio.emit(
            "new_product",
            {
                "product_id": product_id,
                "product_name": name,
                "category": category,
                "price": float(price or 0),
                "quantity": int(quantity or 0),
                "image_path": image_path,
                "farmer_name": session["farmer_name"],
            },
            room="live_products",
        )

        admin_notify(f"{session['farmer_name']} added a product: {name}", url_for("admin_products"))
        flash("Product added successfully.", "success")
        return redirect(url_for("farmer_dashboard"))

    return render_template("add_product.html")


@app.route("/farmer/edit-product/<int:product_id>", methods=["GET", "POST"])
@login_required("farmer")
def edit_product(product_id):
    conn = get_connection()
    product = conn.execute(
        "SELECT * FROM products WHERE product_id=? AND farmer_id=?",
        (product_id, session["farmer_id"]),
    ).fetchone()

    if product is None:
        conn.close()
        flash("Product not found.", "error")
        return redirect(url_for("farmer_dashboard"))

    if request.method == "POST":
        name = request.form.get("productName", "").strip()
        category = request.form.get("category", "").strip()
        price = request.form.get("price", "0")
        quantity = request.form.get("quantity", "0")
        description = request.form.get("description", "").strip()

        new_image = _save_uploaded_image(request.files.get("productImage"))
        image_path = new_image if new_image else product["image_path"]

        conn.execute(
            """UPDATE products SET product_name=?, category=?, price=?, quantity=?,
               description=?, image_path=? WHERE product_id=? AND farmer_id=?""",
            (name, category, float(price or 0), int(quantity or 0), description, image_path,
             product_id, session["farmer_id"]),
        )
        conn.commit()
        conn.close()

        # Live-update anyone looking at this product's details page right now
        socketio.emit(
            "product_updated",
            {"product_id": product_id, "product_name": name, "price": float(price or 0),
             "quantity": int(quantity or 0)},
            room=f"product_{product_id}",
        )

        flash("Product updated successfully.", "success")
        return redirect(url_for("farmer_dashboard"))

    conn.close()
    return render_template("edit_product.html", product=product)


@app.route("/farmer/delete-product/<int:product_id>", methods=["POST"])
@login_required("farmer")
def delete_product(product_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM products WHERE product_id=? AND farmer_id=?",
        (product_id, session["farmer_id"]),
    )
    conn.commit()
    conn.close()

    socketio.emit("product_removed", {"product_id": product_id}, room="live_products")

    flash("Product deleted successfully.", "success")
    return redirect(url_for("farmer_dashboard"))


def _save_uploaded_image(file_storage):
    if not file_storage or file_storage.filename == "":
        return None
    if not allowed_file(file_storage.filename):
        return None

    filename = secure_filename(file_storage.filename)
    unique_name = f"{int(datetime.now(timezone.utc).timestamp() * 1000)}_{filename}"
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    file_storage.save(os.path.join(app.config["UPLOAD_FOLDER"], unique_name))
    return f"images/{unique_name}"


# ============================================================
# Consumer area
# ============================================================

@app.route("/consumer/dashboard")
@login_required("consumer")
def consumer_dashboard():
    return render_template("consumer_dashboard.html")


@app.route("/products")
def view_products():
    """Flipkart-style listing: search + category + price range + in-stock + sort."""
    keyword = (request.args.get("keyword") or request.args.get("q") or "").strip()
    category = request.args.get("category", "").strip()
    min_price = request.args.get("min_price", type=float)
    max_price = request.args.get("max_price", type=float)
    in_stock = request.args.get("in_stock") == "1"
    sort = request.args.get("sort", "new")

    where, params = ["f.is_active = 1"], []
    if keyword:
        where.append("(p.product_name LIKE ? OR p.category LIKE ? OR p.description LIKE ? OR f.name LIKE ?)")
        params += [f"%{keyword}%"] * 4
    if category:
        where.append("p.category = ?")
        params.append(category)
    if min_price is not None:
        where.append("p.price >= ?")
        params.append(min_price)
    if max_price is not None:
        where.append("p.price <= ?")
        params.append(max_price)
    if in_stock:
        where.append("p.quantity > 0")

    order_by = {
        "new": "p.created_at DESC", "price_asc": "p.price ASC",
        "price_desc": "p.price DESC", "name": "p.product_name ASC",
    }.get(sort, "p.created_at DESC")

    sql = """SELECT p.*, f.name AS farmer_name, f.is_online AS farmer_online
             FROM products p JOIN farmers f ON p.farmer_id = f.farmer_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + order_by

    conn = get_connection()
    products = conn.execute(sql, params).fetchall()
    cat_counts = {r["category"]: r["c"] for r in conn.execute(
        "SELECT category, COUNT(*) AS c FROM products GROUP BY category").fetchall()}
    conn.close()
    return render_template(
        "view_products.html", products=products, keyword=keyword, category=category,
        min_price=min_price, max_price=max_price, in_stock=in_stock, sort=sort,
        cat_counts=cat_counts,
    )


@app.route("/api/suggest")
def api_suggest():
    """Search-box autocomplete: matching product names and categories."""
    q = request.args.get("q", "").strip()
    if len(q) < 1:
        return jsonify([])
    conn = get_connection()
    names = conn.execute(
        """SELECT DISTINCT p.product_name AS label FROM products p JOIN farmers f ON p.farmer_id=f.farmer_id
           WHERE f.is_active=1 AND p.product_name LIKE ? LIMIT 6""", (f"%{q}%",)
    ).fetchall()
    conn.close()
    out = [{"label": r["label"], "type": "product"} for r in names]
    out += [{"label": c, "type": "category"} for c, _ in CATEGORIES if q.lower() in c.lower()]
    return jsonify(out[:8])


@app.route("/product/<int:product_id>")
def product_details(product_id):
    conn = get_connection()
    product = conn.execute(
        """SELECT p.*, f.name AS farmer_name, f.mobile AS farmer_mobile,
                  f.is_online AS farmer_online, f.farmer_id AS farmer_id, f.is_active AS farmer_active
           FROM products p JOIN farmers f ON p.farmer_id = f.farmer_id
           WHERE p.product_id=?""",
        (product_id,),
    ).fetchone()
    conn.close()

    if product is None or (not product["farmer_active"] and session.get("role") != "admin"):
        flash("Product not found.", "error")
        return redirect(url_for("view_products"))

    room_id = None
    chat_history = []
    # If a consumer is logged in, prepare their private chat room with this farmer
    if session.get("role") == "consumer":
        consumer_id = session["consumer_id"]
        room_id = f"p{product_id}_f{product['farmer_id']}_c{consumer_id}"
        conn = get_connection()
        chat_history = conn.execute(
            "SELECT * FROM chat_messages WHERE room_id=? ORDER BY created_at ASC",
            (room_id,),
        ).fetchall()
        # Mark farmer's messages as read now that the consumer opened the page
        conn.execute(
            "UPDATE chat_messages SET is_read=1 WHERE room_id=? AND sender_role='farmer'",
            (room_id,),
        )
        conn.commit()
        conn.close()

    conn = get_connection()
    similar = conn.execute(
        """SELECT p.*, f.name AS farmer_name, f.is_online AS farmer_online
           FROM products p JOIN farmers f ON p.farmer_id = f.farmer_id
           WHERE f.is_active=1 AND p.category=? AND p.product_id<>? ORDER BY p.created_at DESC LIMIT 5""",
        (product["category"], product_id),
    ).fetchall()
    conn.close()

    return render_template(
        "product_details.html",
        product=product,
        room_id=room_id,
        chat_history=chat_history,
        similar=similar,
    )


# ============================================================
# Farmer-side chat inbox (list of conversations + chat window)
# ============================================================

@app.route("/farmer/inbox")
@login_required("farmer")
def farmer_inbox():
    conn = get_connection()
    conversations = conn.execute(
        """SELECT room_id, product_id, consumer_id,
                  (SELECT c.name FROM consumers c WHERE c.consumer_id = chat_messages.consumer_id) AS consumer_name,
                  (SELECT pr.product_name FROM products pr WHERE pr.product_id = chat_messages.product_id) AS product_name,
                  MAX(created_at) AS last_time,
                  SUM(CASE WHEN sender_role='consumer' AND is_read=0 THEN 1 ELSE 0 END) AS unread
           FROM chat_messages
           WHERE farmer_id=?
           GROUP BY room_id, product_id, consumer_id
           ORDER BY last_time DESC""",
        (session["farmer_id"],),
    ).fetchall()
    conn.close()
    return render_template("farmer_inbox.html", conversations=conversations)


@app.route("/chat/<room_id>")
def chat_room(room_id):
    """
    Shared chat-window page for a given room_id, usable by either side.
    room_id format: p<product_id>_f<farmer_id>_c<consumer_id>
    """
    try:
        parts = room_id.replace("p", "", 1).split("_f")
        product_id = int(parts[0])
        farmer_id, consumer_id = parts[1].split("_c")
        farmer_id = int(farmer_id)
        consumer_id = int(consumer_id)
    except Exception:
        flash("Invalid conversation.", "error")
        return redirect(url_for("index"))

    role, user_id, _ = current_user()
    if role == "farmer" and user_id != farmer_id:
        flash("You don't have access to this conversation.", "error")
        return redirect(url_for("farmer_inbox"))
    if role == "consumer" and user_id != consumer_id:
        flash("You don't have access to this conversation.", "error")
        return redirect(url_for("index"))
    if role is None:
        flash("Please login to view this conversation.", "error")
        return redirect(url_for("login", role="consumer"))

    conn = get_connection()
    product = conn.execute("SELECT * FROM products WHERE product_id=?", (product_id,)).fetchone()
    other_name = None
    if role == "farmer":
        row = conn.execute("SELECT name FROM consumers WHERE consumer_id=?", (consumer_id,)).fetchone()
        other_name = row["name"] if row else "Consumer"
    else:
        row = conn.execute("SELECT name FROM farmers WHERE farmer_id=?", (farmer_id,)).fetchone()
        other_name = row["name"] if row else "Farmer"

    history = conn.execute(
        "SELECT * FROM chat_messages WHERE room_id=? ORDER BY created_at ASC", (room_id,)
    ).fetchall()
    conn.execute(
        "UPDATE chat_messages SET is_read=1 WHERE room_id=? AND sender_role=?",
        (room_id, "consumer" if role == "farmer" else "farmer"),
    )
    conn.commit()
    conn.close()

    return render_template(
        "chat_room.html",
        room_id=room_id, product=product, other_name=other_name,
        history=history, product_id=product_id, farmer_id=farmer_id, consumer_id=consumer_id,
    )


# ============================================================
# Cart, checkout (Cash on Delivery) and orders
# ============================================================

def _cart_rows(consumer_id, only_product=None):
    """Cart lines joined with product + farmer info (optionally just one product)."""
    sql = """SELECT ci.cart_item_id, ci.quantity, p.product_id, p.product_name, p.price,
                    p.quantity AS stock, p.image_path, p.category,
                    f.farmer_id, f.name AS farmer_name
             FROM cart_items ci
             JOIN products p ON ci.product_id = p.product_id
             JOIN farmers f ON p.farmer_id = f.farmer_id
             WHERE ci.consumer_id = ?"""
    params = [consumer_id]
    if only_product:
        sql += " AND p.product_id = ?"
        params.append(only_product)
    sql += " ORDER BY ci.added_at DESC"
    conn = get_connection()
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    for r in rows:
        r["line_total"] = r["price"] * r["quantity"]
    return rows


@app.route("/cart")
@login_required("consumer")
def cart():
    rows = _cart_rows(session["consumer_id"])
    subtotal = sum((r["line_total"] for r in rows), 0)
    return render_template("cart.html", rows=rows, subtotal=subtotal)


@app.route("/cart/add/<int:product_id>", methods=["POST"])
@login_required("consumer")
def cart_add(product_id):
    qty = max(1, request.form.get("qty", type=int) or 1)
    conn = get_connection()
    p = conn.execute("SELECT product_id, quantity FROM products WHERE product_id=?", (product_id,)).fetchone()
    ok, msg = True, "Added to cart."
    if not p:
        ok, msg = False, "Product not found."
    elif p["quantity"] < 1:
        ok, msg = False, "Sorry, this product is out of stock."
    else:
        conn.execute(
            """INSERT INTO cart_items (consumer_id, product_id, quantity) VALUES (?, ?, ?)
               ON DUPLICATE KEY UPDATE quantity = LEAST(quantity + ?, ?)""",
            (session["consumer_id"], product_id, min(qty, p["quantity"]), qty, p["quantity"]),
        )
        conn.commit()
    conn.close()

    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": ok, "message": msg, "cart_count": _cart_count(session["consumer_id"])}), (200 if ok else 400)
    flash(msg, "success" if ok else "error")
    return redirect(_safe_next(request.form.get("next")) or url_for("cart"))


@app.route("/cart/update/<int:item_id>", methods=["POST"])
@login_required("consumer")
def cart_update(item_id):
    qty = request.form.get("qty", type=int) or 0
    conn = get_connection()
    row = conn.execute(
        """SELECT ci.cart_item_id, p.quantity AS stock FROM cart_items ci
           JOIN products p ON ci.product_id = p.product_id
           WHERE ci.cart_item_id=? AND ci.consumer_id=?""",
        (item_id, session["consumer_id"]),
    ).fetchone()
    if row:
        if qty <= 0:
            conn.execute("DELETE FROM cart_items WHERE cart_item_id=?", (item_id,))
        else:
            conn.execute("UPDATE cart_items SET quantity=? WHERE cart_item_id=?", (min(qty, max(row["stock"], 1)), item_id))
        conn.commit()
    conn.close()
    return redirect(url_for("cart"))


@app.route("/cart/remove/<int:item_id>", methods=["POST"])
@login_required("consumer")
def cart_remove(item_id):
    conn = get_connection()
    conn.execute("DELETE FROM cart_items WHERE cart_item_id=? AND consumer_id=?", (item_id, session["consumer_id"]))
    conn.commit()
    conn.close()
    flash("Item removed from cart.", "success")
    return redirect(url_for("cart"))


@app.route("/buy-now/<int:product_id>", methods=["POST"])
@login_required("consumer")
def buy_now(product_id):
    """Puts the product in the cart (qty 1 if new) and jumps to checkout for just that item."""
    conn = get_connection()
    p = conn.execute("SELECT quantity FROM products WHERE product_id=?", (product_id,)).fetchone()
    if not p or p["quantity"] < 1:
        conn.close()
        flash("Sorry, this product is out of stock.", "error")
        return redirect(url_for("product_details", product_id=product_id))
    conn.execute(
        "INSERT IGNORE INTO cart_items (consumer_id, product_id, quantity) VALUES (?, ?, 1)",
        (session["consumer_id"], product_id),
    )
    conn.commit()
    conn.close()
    return redirect(url_for("checkout", only=product_id))


@app.route("/checkout", methods=["GET", "POST"])
@login_required("consumer")
def checkout():
    cid = session["consumer_id"]
    only = request.values.get("only", type=int)
    rows = _cart_rows(cid, only)
    if not rows:
        flash("Your cart is empty.", "error")
        return redirect(url_for("cart"))
    subtotal = sum((r["line_total"] for r in rows), 0)

    conn = get_connection()
    me = conn.execute("SELECT name, mobile, address FROM consumers WHERE consumer_id=?", (cid,)).fetchone()
    conn.close()

    if request.method == "POST":
        address = request.form.get("address", "").strip()
        mobile = request.form.get("mobile", "").strip()
        if not address or not (mobile.isdigit() and len(mobile) == 10):
            flash("Please enter a delivery address and a valid 10-digit mobile number.", "error")
            return render_template("checkout.html", rows=rows, subtotal=subtotal, me=me, only=only,
                                   address=address, mobile=mobile)

        ref = "FCI" + secrets.token_hex(4).upper()
        placed, skipped = [], []
        conn = get_connection()
        for r in rows:
            # Atomic stock check + decrement: fails if someone else bought it first.
            cur = conn.execute(
                "UPDATE products SET quantity = quantity - ? WHERE product_id=? AND quantity >= ?",
                (r["quantity"], r["product_id"], r["quantity"]),
            )
            if cur.rowcount == 0:
                skipped.append(r["product_name"])
                continue
            conn.execute(
                """INSERT INTO orders (order_ref, consumer_id, farmer_id, product_id, product_name, image_path,
                                       unit_price, quantity, total, delivery_address, contact_mobile)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ref, cid, r["farmer_id"], r["product_id"], r["product_name"], r["image_path"],
                 r["price"], r["quantity"], r["line_total"], address, mobile),
            )
            conn.execute("DELETE FROM cart_items WHERE cart_item_id=?", (r["cart_item_id"],))
            placed.append(r)
        conn.commit()
        conn.close()

        if skipped:
            flash("Not enough stock for: " + ", ".join(skipped) + ". Those items stay in your cart.", "error")
        if not placed:
            return redirect(url_for("cart"))

        # ---- real-time: tell each farmer about their new order(s) + sync stock on open pages
        by_farmer = {}
        for r in placed:
            by_farmer.setdefault(r["farmer_id"], []).append(r)
            socketio.emit(
                "product_updated",
                {"product_id": r["product_id"], "product_name": r["product_name"],
                 "price": float(r["price"]), "quantity": r["stock"] - r["quantity"]},
                room=f"product_{r['product_id']}",
            )
        for farmer_id, items in by_farmer.items():
            names = ", ".join(f"{i['product_name']} x{i['quantity']}" for i in items)
            total = sum(i["line_total"] for i in items)
            socketio.emit("new_order", {"order_ref": ref, "summary": names, "total": float(total)},
                          room=f"farmer_{farmer_id}")
            create_notification("farmer", farmer_id, f"New order {ref} from {session['consumer_name']}",
                                f"{names} - Rs. {total:.2f} (Cash on Delivery)", url_for("farmer_orders"))

        admin_notify(f"New order {ref} - Rs. {sum(r['line_total'] for r in placed):.2f}", url_for("admin_orders"))
        flash(f"Order {ref} placed successfully! Pay cash on delivery.", "success")
        return redirect(url_for("my_orders"))

    return render_template("checkout.html", rows=rows, subtotal=subtotal, me=me, only=only,
                           address=me["address"], mobile=me["mobile"])


def _group_orders(rows):
    """Groups order lines that share an order_ref (one checkout) into one block."""
    groups, index = [], {}
    for r in rows:
        g = index.get(r["order_ref"])
        if g is None:
            g = {"ref": r["order_ref"], "created_at": r["created_at"], "address": r["delivery_address"],
                 "items": [], "total": 0}
            index[r["order_ref"]] = g
            groups.append(g)
        g["items"].append(r)
        if r["status"] != "Cancelled":
            g["total"] += r["total"]
    return groups


@app.route("/orders")
@login_required("consumer")
def my_orders():
    conn = get_connection()
    rows = conn.execute(
        """SELECT o.*, f.name AS farmer_name, f.mobile AS farmer_mobile
           FROM orders o JOIN farmers f ON o.farmer_id = f.farmer_id
           WHERE o.consumer_id=? ORDER BY o.created_at DESC, o.order_id DESC""",
        (session["consumer_id"],),
    ).fetchall()
    conn.close()
    return render_template("orders.html", groups=_group_orders(rows), steps=ORDER_STEPS)


def _change_order_status(order_id, new_status, role, user_id):
    """
    Shared status-change logic. Farmers move an order forward (or cancel it);
    consumers may only cancel while it is still 'Placed'. Cancelling puts the
    stock back. Returns (order_row, error_message).
    """
    if new_status not in ALL_STATUSES:
        return None, "Invalid status."
    conn = get_connection()
    if role == "admin":
        o = conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
    else:
        col = "farmer_id" if role == "farmer" else "consumer_id"
        o = conn.execute(f"SELECT * FROM orders WHERE order_id=? AND {col}=?", (order_id, user_id)).fetchone()
    if not o:
        conn.close()
        return None, "Order not found."
    cur_status = o["status"]
    if cur_status == "Cancelled" or (cur_status == "Delivered" and role != "admin"):
        conn.close()
        return None, f"This order is already {cur_status.lower()}."
    if new_status == cur_status:
        conn.close()
        return None, "Status is unchanged."
    if role == "consumer" and not (new_status == "Cancelled" and cur_status == "Placed"):
        conn.close()
        return None, "You can only cancel an order before it is packed."
    if role != "admin" and new_status != "Cancelled" and ORDER_STEPS.index(new_status) <= ORDER_STEPS.index(cur_status):
        conn.close()
        return None, "Status can only move forward."

    restored_qty = None
    if new_status == "Cancelled" and o["product_id"]:
        conn.execute("UPDATE products SET quantity = quantity + ? WHERE product_id=?", (o["quantity"], o["product_id"]))
        restored_qty = conn.execute("SELECT quantity, price FROM products WHERE product_id=?", (o["product_id"],)).fetchone()
    conn.execute("UPDATE orders SET status=? WHERE order_id=?", (new_status, order_id))
    conn.commit()
    conn.close()

    payload = {"order_id": order_id, "status": new_status, "order_ref": o["order_ref"]}
    socketio.emit("order_status", payload, room=f"consumer_{o['consumer_id']}")
    socketio.emit("order_status", payload, room=f"farmer_{o['farmer_id']}")
    if restored_qty:
        socketio.emit("product_updated",
                      {"product_id": o["product_id"], "product_name": o["product_name"],
                       "price": float(restored_qty["price"]), "quantity": restored_qty["quantity"]},
                      room=f"product_{o['product_id']}")
    if role in ("farmer", "admin"):
        create_notification("consumer", o["consumer_id"], f"Order {o['order_ref']}: {o['product_name']} is now {new_status}",
                            "Tap to track your order.", url_for("my_orders"))
    if role == "admin":
        create_notification("farmer", o["farmer_id"], f"Order {o['order_ref']} set to {new_status} by admin",
                            f"{o['product_name']} x{o['quantity']}", url_for("farmer_orders"))
    elif role == "consumer":
        create_notification("farmer", o["farmer_id"], f"Order {o['order_ref']} cancelled by the customer",
                            f"{o['product_name']} x{o['quantity']}", url_for("farmer_orders"))
    return o, None


@app.route("/orders/<int:order_id>/cancel", methods=["POST"])
@login_required("consumer")
def cancel_order(order_id):
    _, err = _change_order_status(order_id, "Cancelled", "consumer", session["consumer_id"])
    flash(err or "Order cancelled.", "error" if err else "success")
    return redirect(url_for("my_orders"))


@app.route("/farmer/orders")
@login_required("farmer")
def farmer_orders():
    status = request.args.get("status", "")
    conn = get_connection()
    sql = """SELECT o.*, c.name AS consumer_name FROM orders o
             JOIN consumers c ON o.consumer_id = c.consumer_id WHERE o.farmer_id=?"""
    params = [session["farmer_id"]]
    if status in ALL_STATUSES:
        sql += " AND o.status=?"
        params.append(status)
    sql += " ORDER BY o.created_at DESC, o.order_id DESC"
    orders = conn.execute(sql, params).fetchall()
    counts = {r["status"]: r["c"] for r in conn.execute(
        "SELECT status, COUNT(*) AS c FROM orders WHERE farmer_id=? GROUP BY status", (session["farmer_id"],)).fetchall()}
    conn.close()
    return render_template("farmer_orders.html", orders=orders, counts=counts, status=status,
                           statuses=ALL_STATUSES, steps=ORDER_STEPS)


@app.route("/farmer/orders/<int:order_id>/status", methods=["POST"])
@login_required("farmer")
def farmer_order_status(order_id):
    _, err = _change_order_status(order_id, request.form.get("status", ""), "farmer", session["farmer_id"])
    flash(err or "Order status updated.", "error" if err else "success")
    return redirect(request.referrer or url_for("farmer_orders"))


# ============================================================
# Contact page
# ============================================================

@app.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        message = request.form.get("message", "").strip()

        conn = get_connection()
        conn.execute(
            "INSERT INTO contact_messages (name, email, message) VALUES (?, ?, ?)",
            (name, email, message),
        )
        conn.commit()
        conn.close()

        admin_notify(f"New contact message from {name}", url_for("admin_messages"))
        flash("Thank you! Your message has been sent successfully.", "success")
        return redirect(url_for("contact"))

    return render_template("contact.html")


@app.route("/notifications/recent")
def recent_notifications():
    """Latest notifications for the bell dropdown."""
    role, user_id, _ = current_user()
    if not (role and user_id):
        return jsonify([])
    conn = get_connection()
    rows = conn.execute(
        """SELECT title, body, link, is_read, created_at FROM notifications
           WHERE recipient_role=? AND recipient_id=? ORDER BY notification_id DESC LIMIT 8""",
        (role, user_id),
    ).fetchall()
    conn.close()
    return jsonify([{"title": r["title"], "body": r["body"], "link": r["link"],
                     "is_read": bool(r["is_read"]), "created_at": str(r["created_at"])} for r in rows])


@app.route("/notifications/mark-read", methods=["POST"])
def mark_notifications_read():
    role, user_id, _ = current_user()
    if role and user_id:
        conn = get_connection()
        conn.execute(
            "UPDATE notifications SET is_read=1 WHERE recipient_role=? AND recipient_id=?",
            (role, user_id),
        )
        conn.commit()
        conn.close()
    return jsonify({"ok": True})


# ============================================================
# Admin panel
# ============================================================

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("role") == "admin":
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_connection()
        admin = conn.execute("SELECT * FROM admins WHERE email=?", (email,)).fetchone()
        conn.close()
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session["role"] = "admin"
            session["admin_id"] = admin["admin_id"]
            session["admin_name"] = admin["name"]
            session["csrf"] = secrets.token_hex(16)
            return redirect(url_for("admin_dashboard"))
        flash("Invalid admin email or password.", "error")
    return render_template("admin_login.html")


@app.route("/admin")
@admin_required
def admin_dashboard():
    conn = get_connection()
    stats = conn.execute(
        """SELECT (SELECT COUNT(*) FROM farmers) AS farmers,
                  (SELECT COUNT(*) FROM consumers) AS consumers,
                  (SELECT COUNT(*) FROM products) AS products,
                  (SELECT COUNT(*) FROM orders) AS orders,
                  (SELECT COALESCE(SUM(total), 0) FROM orders WHERE status='Delivered') AS revenue,
                  (SELECT COUNT(*) FROM orders WHERE status='Placed') AS pending,
                  (SELECT COUNT(*) FROM products WHERE quantity <= 10) AS low_stock,
                  (SELECT COUNT(*) FROM contact_messages WHERE is_read=0) AS unread_msgs,
                  (SELECT COUNT(*) FROM farmers WHERE is_online=1) AS online_farmers,
                  (SELECT COUNT(*) FROM consumers WHERE is_online=1) AS online_consumers"""
    ).fetchone()
    status_counts = {r["status"]: r["c"] for r in conn.execute(
        "SELECT status, COUNT(*) AS c FROM orders GROUP BY status").fetchall()}
    per_day = {str(r["d"]): r["c"] for r in conn.execute(
        """SELECT DATE(created_at) AS d, COUNT(*) AS c FROM orders
           WHERE created_at >= (CURRENT_DATE - INTERVAL 6 DAY) GROUP BY DATE(created_at)""").fetchall()}
    top_products = conn.execute(
        """SELECT product_name, SUM(quantity) AS sold, SUM(total) AS revenue FROM orders
           WHERE status <> 'Cancelled' GROUP BY product_name ORDER BY sold DESC LIMIT 5""").fetchall()
    recent_orders = conn.execute(
        """SELECT o.*, c.name AS consumer_name, f.name AS farmer_name FROM orders o
           JOIN consumers c ON o.consumer_id=c.consumer_id JOIN farmers f ON o.farmer_id=f.farmer_id
           ORDER BY o.order_id DESC LIMIT 8""").fetchall()
    recent_messages = conn.execute(
        "SELECT * FROM contact_messages ORDER BY message_id DESC LIMIT 5").fetchall()
    low_stock = conn.execute(
        """SELECT p.product_id, p.product_name, p.quantity, f.name AS farmer_name FROM products p
           JOIN farmers f ON p.farmer_id=f.farmer_id WHERE p.quantity <= 10 ORDER BY p.quantity ASC LIMIT 5""").fetchall()
    admin = conn.execute("SELECT password_hash FROM admins WHERE admin_id=?", (session["admin_id"],)).fetchone()
    conn.close()

    # last 7 days, oldest first, with zeros for quiet days
    today = datetime.now().date()
    days = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        days.append({"label": d.strftime("%a"), "count": per_day.get(str(d), 0)})
    peak = max([d["count"] for d in days] + [1])
    default_password = bool(admin) and check_password_hash(admin["password_hash"], DEFAULT_ADMIN_PASSWORD)
    return render_template("admin_dashboard.html", stats=stats, status_counts=status_counts, days=days, peak=peak,
                           top_products=top_products, recent_orders=recent_orders, recent_messages=recent_messages,
                           low_stock=low_stock, statuses=ALL_STATUSES, default_password=default_password)


# ---------- farmers & consumers ----------
@app.route("/admin/<any(farmers, consumers):kind>")
@admin_required
def admin_users(kind):
    q = request.args.get("q", "").strip()
    like = f"%{q}%"
    conn = get_connection()
    if kind == "farmers":
        sql = """SELECT u.*, (SELECT COUNT(*) FROM products WHERE farmer_id=u.farmer_id) AS products,
                        (SELECT COUNT(*) FROM orders WHERE farmer_id=u.farmer_id) AS orders,
                        u.farmer_id AS uid FROM farmers u"""
    else:
        sql = """SELECT u.*, (SELECT COUNT(*) FROM orders WHERE consumer_id=u.consumer_id) AS orders,
                        (SELECT COALESCE(SUM(total), 0) FROM orders WHERE consumer_id=u.consumer_id AND status<>'Cancelled') AS spent,
                        u.consumer_id AS uid FROM consumers u"""
    params = []
    if q:
        sql += " WHERE u.name LIKE ? OR u.email LIKE ? OR u.mobile LIKE ?"
        params = [like, like, like]
    users = conn.execute(sql + " ORDER BY u.created_at DESC", params).fetchall()
    conn.close()
    return render_template("admin_users.html", kind=kind, users=users, q=q)


@app.route("/admin/<any(farmers, consumers):kind>/<int:uid>/toggle", methods=["POST"])
@admin_required
def admin_user_toggle(kind, uid):
    role = kind[:-1]
    table, id_col = _user_table(role)
    conn = get_connection()
    row = conn.execute(f"SELECT name, is_active FROM {table} WHERE {id_col}=?", (uid,)).fetchone()
    if row:
        new_state = 0 if row["is_active"] else 1
        conn.execute(f"UPDATE {table} SET is_active=?, is_online=IF(?=0, 0, is_online) WHERE {id_col}=?", (new_state, new_state, uid))
        conn.commit()
        flash(f"{row['name']} has been {'unblocked' if new_state else 'blocked'}.", "success")
        if not new_state:   # kick them out right now if they are on the site
            socketio.emit("account_blocked", {}, room=f"{role}_{uid}")
            socketio.emit("presence_update", {"role": role, "id": uid, "online": False})
            if role == "farmer":   # their listings disappear from open pages
                for r in conn.execute("SELECT product_id FROM products WHERE farmer_id=?", (uid,)).fetchall():
                    socketio.emit("product_removed", {"product_id": r["product_id"]}, room="live_products")
    conn.close()
    return redirect(request.referrer or url_for("admin_users", kind=kind))


@app.route("/admin/<any(farmers, consumers):kind>/<int:uid>/delete", methods=["POST"])
@admin_required
def admin_user_delete(kind, uid):
    role = kind[:-1]
    table, id_col = _user_table(role)
    conn = get_connection()
    row = conn.execute(f"SELECT name FROM {table} WHERE {id_col}=?", (uid,)).fetchone()
    if row:
        product_ids = []
        if role == "farmer":
            product_ids = [r["product_id"] for r in conn.execute(
                "SELECT product_id FROM products WHERE farmer_id=?", (uid,)).fetchall()]
        conn.execute(f"DELETE FROM {table} WHERE {id_col}=?", (uid,))   # FK cascades remove products/orders/cart/chat
        conn.commit()
        socketio.emit("account_blocked", {}, room=f"{role}_{uid}")
        for pid in product_ids:
            socketio.emit("product_removed", {"product_id": pid}, room="live_products")
        flash(f"{row['name']} and all of their data were deleted.", "success")
    conn.close()
    return redirect(url_for("admin_users", kind=kind))


@app.route("/admin/users/<any(farmers, consumers):kind>/<int:uid>/reset-password", methods=["POST"])
@admin_required
def admin_user_reset_password(kind, uid):
    """Gives the user a new temporary password (shown once) when they are locked out."""
    table, id_col = _user_table(kind[:-1])
    temp = secrets.token_urlsafe(6)
    conn = get_connection()
    cur = conn.execute(f"UPDATE {table} SET password_hash=? WHERE {id_col}=?", (generate_password_hash(temp), uid))
    conn.commit()
    conn.close()
    if cur.rowcount:
        flash(f"Temporary password: {temp}  (share it with the user - it is shown only once)", "success")
    return redirect(request.referrer or url_for("admin_users", kind=kind))


# ---------- products ----------
@app.route("/admin/products")
@admin_required
def admin_products():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    where, params = [], []
    if q:
        where.append("(p.product_name LIKE ? OR f.name LIKE ?)")
        params += [f"%{q}%"] * 2
    if category:
        where.append("p.category = ?")
        params.append(category)
    sql = """SELECT p.*, f.name AS farmer_name,
                    (SELECT COALESCE(SUM(quantity), 0) FROM orders WHERE product_id=p.product_id AND status<>'Cancelled') AS sold
             FROM products p JOIN farmers f ON p.farmer_id=f.farmer_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    conn = get_connection()
    products = conn.execute(sql + " ORDER BY p.created_at DESC", params).fetchall()
    conn.close()
    return render_template("admin_products.html", products=products, q=q, category=category)


@app.route("/admin/products/<int:product_id>/delete", methods=["POST"])
@admin_required
def admin_product_delete(product_id):
    conn = get_connection()
    row = conn.execute("SELECT product_name FROM products WHERE product_id=?", (product_id,)).fetchone()
    if row:
        conn.execute("DELETE FROM products WHERE product_id=?", (product_id,))
        conn.commit()
        socketio.emit("product_removed", {"product_id": product_id}, room="live_products")
        flash(f"Product '{row['product_name']}' deleted.", "success")
    conn.close()
    return redirect(request.referrer or url_for("admin_products"))


# ---------- orders ----------
@app.route("/admin/orders")
@admin_required
def admin_orders():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    where, params = [], []
    if status in ALL_STATUSES:
        where.append("o.status = ?")
        params.append(status)
    if q:
        where.append("(o.order_ref LIKE ? OR o.product_name LIKE ? OR c.name LIKE ? OR f.name LIKE ?)")
        params += [f"%{q}%"] * 4
    sql = """SELECT o.*, c.name AS consumer_name, f.name AS farmer_name FROM orders o
             JOIN consumers c ON o.consumer_id=c.consumer_id JOIN farmers f ON o.farmer_id=f.farmer_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    conn = get_connection()
    orders = conn.execute(sql + " ORDER BY o.order_id DESC", params).fetchall()
    counts = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) AS c FROM orders GROUP BY status").fetchall()}
    conn.close()
    total = sum((o["total"] for o in orders if o["status"] != "Cancelled"), 0)
    return render_template("admin_orders.html", orders=orders, counts=counts, status=status, q=q,
                           statuses=ALL_STATUSES, total=total)


@app.route("/admin/orders/<int:order_id>/status", methods=["POST"])
@admin_required
def admin_order_status(order_id):
    _, err = _change_order_status(order_id, request.form.get("status", ""), "admin", session["admin_id"])
    flash(err or "Order status updated.", "error" if err else "success")
    return redirect(request.referrer or url_for("admin_orders"))


# ---------- contact messages ----------
@app.route("/admin/messages")
@admin_required
def admin_messages():
    only_unread = request.args.get("unread") == "1"
    conn = get_connection()
    sql = "SELECT * FROM contact_messages" + (" WHERE is_read=0" if only_unread else "") + " ORDER BY message_id DESC"
    messages = conn.execute(sql).fetchall()
    conn.close()
    return render_template("admin_messages.html", messages=messages, only_unread=only_unread)


@app.route("/admin/messages/<int:message_id>/<any(read, unread, delete):action>", methods=["POST"])
@admin_required
def admin_message_action(message_id, action):
    conn = get_connection()
    if action == "delete":
        conn.execute("DELETE FROM contact_messages WHERE message_id=?", (message_id,))
    else:
        conn.execute("UPDATE contact_messages SET is_read=? WHERE message_id=?", (1 if action == "read" else 0, message_id))
    conn.commit()
    conn.close()
    return redirect(request.referrer or url_for("admin_messages"))


# ---------- account + CSV export ----------
@app.route("/admin/account", methods=["GET", "POST"])
@admin_required
def admin_account():
    if request.method == "POST":
        current = request.form.get("current", "")
        new = request.form.get("new", "")
        conn = get_connection()
        admin = conn.execute("SELECT * FROM admins WHERE admin_id=?", (session["admin_id"],)).fetchone()
        if not check_password_hash(admin["password_hash"], current):
            flash("Current password is incorrect.", "error")
        elif len(new) < 8:
            flash("New password must be at least 8 characters.", "error")
        else:
            conn.execute("UPDATE admins SET password_hash=? WHERE admin_id=?", (generate_password_hash(new), admin["admin_id"]))
            conn.commit()
            flash("Password changed.", "success")
        conn.close()
        return redirect(url_for("admin_account"))
    conn = get_connection()
    admin = conn.execute("SELECT name, email FROM admins WHERE admin_id=?", (session["admin_id"],)).fetchone()
    conn.close()
    return render_template("admin_account.html", admin=admin)


EXPORTS = {
    "orders": "SELECT order_ref, created_at, product_name, quantity, unit_price, total, status, delivery_address, contact_mobile FROM orders ORDER BY order_id DESC",
    "products": "SELECT p.product_id, p.product_name, p.category, p.price, p.quantity, f.name AS farmer, p.created_at FROM products p JOIN farmers f ON p.farmer_id=f.farmer_id ORDER BY p.product_id",
    "farmers": "SELECT farmer_id, name, mobile, email, address, is_active, created_at FROM farmers ORDER BY farmer_id",
    "consumers": "SELECT consumer_id, name, mobile, email, address, is_active, created_at FROM consumers ORDER BY consumer_id",
    "messages": "SELECT message_id, name, email, message, is_read, created_at FROM contact_messages ORDER BY message_id DESC",
}


@app.route("/admin/export/<any(orders, products, farmers, consumers, messages):kind>.csv")
@admin_required
def admin_export(kind):
    conn = get_connection()
    rows = conn.execute(EXPORTS[kind]).fetchall()
    conn.close()
    out = io.StringIO()
    if rows:
        w = csv.DictWriter(out, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            # neutralise spreadsheet formula injection from user-entered text
            w.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in "=+-@" else v) for k, v in r.items()})
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=fci_{kind}.csv"})


# ============================================================
# Socket.IO real-time event handlers
# ============================================================

@socketio.on("connect")
def handle_connect():
    role, user_id, _ = current_user()
    # Everyone auto-joins the "live_products" room so new-product events reach
    # the home page / product listing for any visitor, logged in or not.
    join_room("live_products")

    if role == "admin":
        join_room("admin")      # live admin alerts
        return

    if role and user_id:
        join_room(f"{role}_{user_id}")  # personal room, used for notifications
        key = f"{role}_{user_id}"
        online_sockets.setdefault(key, set()).add(request.sid)

        table = "farmers" if role == "farmer" else "consumers"
        id_col = "farmer_id" if role == "farmer" else "consumer_id"
        conn = get_connection()
        conn.execute(f"UPDATE {table} SET is_online=1 WHERE {id_col}=?", (user_id,))
        conn.commit()
        conn.close()

        socketio.emit("presence_update", {"role": role, "id": user_id, "online": True})


@socketio.on("disconnect")
def handle_disconnect():
    role, user_id, _ = current_user()
    if role in ("farmer", "consumer") and user_id:
        key = f"{role}_{user_id}"
        sockets = online_sockets.get(key, set())
        sockets.discard(request.sid)

        if not sockets:
            online_sockets.pop(key, None)
            table = "farmers" if role == "farmer" else "consumers"
            id_col = "farmer_id" if role == "farmer" else "consumer_id"
            conn = get_connection()
            conn.execute(
                f"UPDATE {table} SET is_online=0, last_seen=CURRENT_TIMESTAMP WHERE {id_col}=?",
                (user_id,),
            )
            conn.commit()
            conn.close()
            socketio.emit("presence_update", {"role": role, "id": user_id, "online": False})


@socketio.on("join_product_room")
def handle_join_product_room(data):
    """Clients viewing a product's details page join this room to receive
    live price/quantity updates if the farmer edits the listing."""
    product_id = data.get("product_id")
    if product_id:
        join_room(f"product_{product_id}")


@socketio.on("join_chat_room")
def handle_join_chat_room(data):
    room_id = data.get("room_id")
    if room_id:
        join_room(room_id)


@socketio.on("send_chat_message")
def handle_send_chat_message(data):
    """
    Expected data: { room_id, product_id, farmer_id, consumer_id, sender_role, message }
    Persists the message, broadcasts it to the room instantly, and creates
    a notification for whichever side did NOT send it.
    """
    room_id = data.get("room_id")
    product_id = data.get("product_id")
    farmer_id = data.get("farmer_id")
    consumer_id = data.get("consumer_id")
    sender_role = data.get("sender_role")
    message = (data.get("message") or "").strip()

    if not (room_id and product_id and farmer_id and consumer_id and sender_role and message):
        return

    # Security check: the sender must actually be logged in as who they claim to be
    role, user_id, sender_name = current_user()
    if role != sender_role:
        return
    if sender_role == "farmer" and user_id != farmer_id:
        return
    if sender_role == "consumer" and user_id != consumer_id:
        return

    conn = get_connection()
    cur = conn.execute(
        """INSERT INTO chat_messages (room_id, product_id, farmer_id, consumer_id, sender_role, message)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (room_id, product_id, farmer_id, consumer_id, sender_role, message),
    )
    conn.commit()
    chat_id = cur.lastrowid
    product = conn.execute("SELECT product_name FROM products WHERE product_id=?", (product_id,)).fetchone()
    conn.close()

    payload = {
        "chat_id": chat_id,
        "room_id": room_id,
        "sender_role": sender_role,
        "sender_name": sender_name,
        "message": message,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    # Instantly deliver to anyone with this chat room open
    emit("new_chat_message", payload, room=room_id)

    # Notify the other party even if they don't have the chat window open
    if sender_role == "farmer":
        recipient_role, recipient_id = "consumer", consumer_id
    else:
        recipient_role, recipient_id = "farmer", farmer_id

    product_name = product["product_name"] if product else "a product"
    create_notification(
        recipient_role, recipient_id,
        title=f"New message from {sender_name}",
        body=f"Re: {product_name} - {message[:60]}",
        link=url_for("chat_room", room_id=room_id),
    )


@socketio.on("typing")
def handle_typing(data):
    """Relays a 'X is typing...' indicator to the other party in the chat room."""
    room_id = data.get("room_id")
    role, user_id, name = current_user()
    if room_id and role:
        emit("typing", {"name": name, "role": role}, room=room_id, include_self=False)


# ============================================================
# Entry point
# ============================================================

def bootstrap():
    """Creates / upgrades tables and the default admin. Runs on import so gunicorn gets it too."""
    if not database_ready():
        print("MySQL tables not found - creating them with sample data...")
        init_db(seed=True)
    else:
        ensure_schema()  # adds any new tables/columns without touching data
    ensure_admin()       # creates the default admin on first run


if os.environ.get("FCI_SKIP_BOOTSTRAP") != "1":
    bootstrap()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print(f"Starting FCI (real-time edition) on http://localhost:{port}")
    # debug=False on purpose (Werkzeug debugger mis-reports closed WebSockets as 500s).
    debug = os.environ.get("FCI_DEBUG") == "1"
    socketio.run(app, host="0.0.0.0", port=port, debug=debug, use_reloader=False, allow_unsafe_werkzeug=True)
