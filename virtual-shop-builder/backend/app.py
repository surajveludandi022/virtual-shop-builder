import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import smtplib
import ssl
import uuid
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from functools import wraps
from html import escape as html_escape
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from flask import Flask, g, has_request_context, jsonify, redirect, request, send_from_directory
from flask_cors import CORS
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(BASE_DIR, "static")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")


def load_env_file(path):
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if value and len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            os.environ.setdefault(key, value)


def env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return int(default)


def env_flag(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


for env_path in [os.path.join(BASE_DIR, ".env"), os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")]:
    load_env_file(env_path)

SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-to-a-random-secret-in-production")
PORT = env_int("PORT", 5000)
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
APP_BASE_URL = os.environ.get("APP_BASE_URL", "").rstrip("/")
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = env_int("SMTP_PORT", 587)
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM_EMAIL = (os.environ.get("SMTP_FROM_EMAIL", "") or SMTP_USERNAME).strip()
SMTP_FROM_NAME = os.environ.get("SMTP_FROM_NAME", "Virtual Shop Builder").strip() or "Virtual Shop Builder"
SMTP_REPLY_TO = os.environ.get("SMTP_REPLY_TO", "").strip()
SMTP_USE_TLS = env_flag("SMTP_USE_TLS", True)
SMTP_USE_SSL = env_flag("SMTP_USE_SSL", False)
SMTP_TIMEOUT = env_int("SMTP_TIMEOUT", 15)
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
RAZORPAY_PLACEHOLDER_KEY_IDS = {
    "",
    "rzp_test_your_key_id",
    "rzp_live_your_key_id",
    "your_test_key_id",
    "your_live_key_id",
}
RAZORPAY_PLACEHOLDER_SECRETS = {
    "",
    "your_test_secret",
    "your_live_secret",
    "change-me",
}
ORDER_STATUSES = [
    "Pending",
    "Preparing",
    "Confirmed",
    "Out for delivery",
    "Delivered",
    "Cancelled",
]

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")
app.config["SECRET_KEY"] = SECRET_KEY
CORS(app, resources={r"/api/*": {"origins": "*"}})


def utc_now():
    return datetime.utcnow().replace(microsecond=0)


def now_string():
    return utc_now().strftime("%Y-%m-%d %H:%M:%S")


def parse_db_datetime(value):
    if not value:
        return utc_now()
    return datetime.fromisoformat(value)


def time_ago(value):
    diff = utc_now() - parse_db_datetime(value)
    seconds = max(int(diff.total_seconds()), 0)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def load_json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def normalize_stock(value):
    qty = max(safe_int(value, 0), 0)
    return qty, 1 if qty > 0 else 0


def ensure_upload_dir():
    os.makedirs(UPLOAD_DIR, exist_ok=True)


def allowed_image_file(filename):
    if not filename or "." not in filename:
        return False
    return filename.rsplit(".", 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS


def save_uploaded_image(file_storage, prefix="img"):
    if not file_storage or not getattr(file_storage, "filename", ""):
        return ""
    if not allowed_image_file(file_storage.filename):
        raise ValueError("Only PNG, JPG, JPEG, GIF, and WEBP images are allowed")
    ensure_upload_dir()
    original = secure_filename(file_storage.filename)
    stem, ext = os.path.splitext(original)
    final_name = f"{prefix}_{uuid.uuid4().hex[:12]}{ext.lower()}"
    final_path = os.path.join(UPLOAD_DIR, final_name)
    file_storage.save(final_path)
    return f"/uploads/{final_name}"


def slugify(value):
    cleaned = "".join(ch.lower() for ch in (value or "") if ch.isalnum())
    return cleaned[:24] or "yourshop"


def json_error(message, status=400):
    return jsonify({"success": False, "error": message}), status


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA journal_mode = WAL")
        g.db.execute("PRAGMA synchronous = NORMAL")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def legacy_schema_detected(db):
    try:
        rows = db.execute("PRAGMA table_info(users)").fetchall()
    except sqlite3.DatabaseError:
        return True
    if not rows:
        return False
    columns = {row["name"] for row in rows}
    return "first_name" not in columns


def reset_schema(db):
    tables = [
        "marketplace_sessions",
        "marketplace_checkouts",
        "marketplace_customers",
        "notifications",
        "discount_codes",
        "offers",
        "customers",
        "orders",
        "products",
        "shops",
        "sessions",
        "users",
    ]
    for table in tables:
        db.execute(f"DROP TABLE IF EXISTS {table}")
    db.commit()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    phone TEXT DEFAULT '',
    otp_code TEXT DEFAULT '',
    otp_expires TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shops (
    id TEXT PRIMARY KEY,
    user_id TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    emoji TEXT DEFAULT 'SHOP',
    tagline TEXT DEFAULT '',
    description TEXT DEFAULT '',
    category TEXT DEFAULT '',
    color TEXT DEFAULT '#4f46e5',
    subdomain TEXT UNIQUE NOT NULL,
    logo_url TEXT DEFAULT '',
    banner_url TEXT DEFAULT '',
    contact_email TEXT DEFAULT '',
    contact_phone TEXT DEFAULT '',
    template TEXT DEFAULT 'minimal',
    plan TEXT DEFAULT 'starter',
    delivery_types TEXT DEFAULT '[]',
    hours TEXT DEFAULT '{}',
    closed_days TEXT DEFAULT '{}',
    delivery_zone TEXT DEFAULT '5 km radius',
    min_order TEXT DEFAULT '$5.00',
    prep_time TEXT DEFAULT '15 minutes',
    delivery_fee REAL DEFAULT 0,
    max_orders INTEGER DEFAULT 10,
    rating REAL DEFAULT 4.8,
    status TEXT DEFAULT 'live',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    name TEXT NOT NULL,
    price REAL NOT NULL,
    emoji TEXT DEFAULT 'PACKAGE',
    image_url TEXT DEFAULT '',
    category TEXT DEFAULT '',
    delivery TEXT DEFAULT 'FOOD',
    description TEXT DEFAULT '',
    offer TEXT DEFAULT '',
    stock_quantity INTEGER DEFAULT 0,
    in_stock INTEGER DEFAULT 1,
    active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    customer TEXT NOT NULL,
    customer_email TEXT DEFAULT '',
    items TEXT NOT NULL,
    items_json TEXT DEFAULT '[]',
    subtotal REAL DEFAULT 0,
    discount_code TEXT DEFAULT '',
    discount_amount REAL DEFAULT 0,
    delivery_fee REAL DEFAULT 0,
    total REAL NOT NULL,
    status TEXT DEFAULT 'Pending',
    delivery TEXT DEFAULT 'FOOD',
    phone TEXT DEFAULT '',
    address TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    payment_method TEXT DEFAULT 'pending',
    payment_status TEXT DEFAULT 'pending',
    payment_id TEXT DEFAULT '',
    razorpay_order_id TEXT DEFAULT '',
    razorpay_signature TEXT DEFAULT '',
    inventory_locked INTEGER DEFAULT 1,
    confirmation_email_sent_at TEXT DEFAULT '',
    confirmation_email_error TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS marketplace_customers (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    name TEXT NOT NULL,
    phone TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS marketplace_sessions (
    token TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES marketplace_customers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS marketplace_checkouts (
    id TEXT PRIMARY KEY,
    customer_id TEXT,
    customer_name TEXT NOT NULL,
    customer_email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    address TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    items_json TEXT NOT NULL,
    order_ids TEXT NOT NULL,
    delivery_groups TEXT NOT NULL,
    coupon_code TEXT DEFAULT '',
    discount_amount REAL DEFAULT 0,
    total REAL NOT NULL,
    payment_method TEXT DEFAULT 'upi',
    payment_status TEXT DEFAULT 'pending',
    payment_id TEXT DEFAULT '',
    razorpay_order_id TEXT DEFAULT '',
    razorpay_signature TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES marketplace_customers(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    total_spent REAL DEFAULT 0,
    order_count INTEGER DEFAULT 0,
    last_order_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS offers (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT DEFAULT 'percentage',
    value TEXT NOT NULL,
    product TEXT DEFAULT 'All products',
    active INTEGER DEFAULT 1,
    uses INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS discount_codes (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    code TEXT NOT NULL,
    discount REAL DEFAULT 0,
    active INTEGER DEFAULT 1,
    uses INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    icon TEXT DEFAULT 'BELL',
    bg TEXT DEFAULT '#dbeafe',
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    unread INTEGER DEFAULT 1,
    category TEXT DEFAULT 'info',
    created_at TEXT NOT NULL,
    FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
);
"""


def default_hours():
    return {
        "Mon": ["11:00", "22:00"],
        "Tue": ["11:00", "22:00"],
        "Wed": ["11:00", "22:00"],
        "Thu": ["11:00", "22:00"],
        "Fri": ["11:00", "23:00"],
        "Sat": ["10:00", "23:00"],
        "Sun": ["12:00", "21:00"],
    }


def default_closed_days():
    return {day: False for day in default_hours().keys()}


def create_user(db, email, password, first_name, last_name, phone):
    user_id = str(uuid.uuid4())
    hashed_pwd = generate_password_hash(password)
    db.execute(
        """
        INSERT INTO users (id, email, password, first_name, last_name, phone, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, email.lower(), hashed_pwd, first_name, last_name, phone, now_string()),
    )
    return user_id


def create_shop(
    db,
    user_id,
    name,
    emoji,
    tagline,
    category,
    color,
    subdomain,
    template="minimal",
    plan="starter",
    delivery_types=None,
    hours=None,
    closed_days=None,
    status="live",
    description="",
    logo_url="",
    banner_url="",
    contact_email="",
    contact_phone="",
    delivery_fee=0.0,
    rating=4.8,
):
    shop_id = str(uuid.uuid4())
    created_at = now_string()
    db.execute(
        """
        INSERT INTO shops (
            id, user_id, name, emoji, tagline, description, category, color, subdomain, logo_url,
            banner_url, contact_email, contact_phone, template, plan, delivery_types, hours,
            closed_days, delivery_fee, rating, created_at, updated_at, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            shop_id,
            user_id,
            name,
            emoji,
            tagline,
            description,
            category,
            color,
            subdomain,
            logo_url,
            banner_url,
            contact_email,
            contact_phone,
            template,
            plan,
            json.dumps(delivery_types or []),
            json.dumps(hours or default_hours()),
            json.dumps(closed_days or default_closed_days()),
            safe_float(delivery_fee, 0),
            safe_float(rating, 4.8),
            created_at,
            created_at,
            status,
        ),
    )
    return shop_id


def create_product(
    db,
    shop_id,
    name,
    price,
    emoji,
    delivery,
    description="",
    offer="",
    active=1,
    image_url="",
    category="",
    stock_quantity=25,
    in_stock=1,
):
    product_id = str(uuid.uuid4())
    created_at = now_string()
    qty, stock_flag = normalize_stock(stock_quantity if stock_quantity is not None else (1 if in_stock else 0))
    db.execute(
        """
        INSERT INTO products (
            id, shop_id, name, price, emoji, image_url, category, delivery, description, offer,
            stock_quantity, in_stock, active, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            product_id,
            shop_id,
            name,
            float(price),
            emoji,
            image_url,
            category,
            delivery,
            description,
            offer,
            qty,
            stock_flag,
            int(active),
            created_at,
            created_at,
        ),
    )
    return product_id


def upsert_customer(db, shop_id, customer_name, customer_email, phone, order_total):
    existing = db.execute(
        """
        SELECT * FROM customers
        WHERE shop_id = ? AND (
            (phone != '' AND phone = ?)
            OR (phone = '' AND name = ?)
        )
        """,
        (shop_id, phone, customer_name),
    ).fetchone()
    current_time = now_string()
    if existing:
        db.execute(
            """
            UPDATE customers
            SET email = ?, phone = ?, total_spent = ?, order_count = ?, last_order_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                customer_email or existing["email"],
                phone or existing["phone"],
                float(existing["total_spent"] or 0) + float(order_total),
                int(existing["order_count"] or 0) + 1,
                current_time,
                current_time,
                existing["id"],
            ),
        )
        return existing["id"]

    customer_id = str(uuid.uuid4())
    db.execute(
        """
        INSERT INTO customers (
            id, shop_id, name, email, phone, total_spent, order_count, last_order_at, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            customer_id,
            shop_id,
            customer_name,
            customer_email,
            phone,
            float(order_total),
            1,
            current_time,
            current_time,
            current_time,
        ),
    )
    return customer_id


def add_notification(db, shop_id, icon, bg, title, body, category):
    db.execute(
        """
        INSERT INTO notifications (id, shop_id, icon, bg, title, body, unread, category, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (str(uuid.uuid4()), shop_id, icon, bg, title, body, category, now_string()),
    )


def create_order_record(
    db,
    shop_id,
    customer,
    items_text,
    total,
    delivery,
    phone="",
    address="",
    notes="",
    payment_method="pending",
    payment_status="pending",
    status="Pending",
    customer_email="",
    items_json=None,
    subtotal=None,
    discount_code="",
    discount_amount=0.0,
    delivery_fee=0.0,
    inventory_locked=1,
):
    order_id = "ORD-" + uuid.uuid4().hex[:8].upper()
    timestamp = now_string()
    subtotal_value = round(safe_float(subtotal, total), 2)
    total_value = round(safe_float(total, 0), 2)
    discount_value = round(safe_float(discount_amount, 0), 2)
    delivery_fee_value = round(safe_float(delivery_fee, 0), 2)
    db.execute(
        """
        INSERT INTO orders (
            id, shop_id, customer, customer_email, items, items_json, subtotal, discount_code,
            discount_amount, delivery_fee, total, status, delivery, phone, address, notes, payment_method,
            payment_status, inventory_locked, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id,
            shop_id,
            customer,
            customer_email,
            items_text,
            json.dumps(items_json or []),
            subtotal_value,
            (discount_code or "").upper(),
            discount_value,
            delivery_fee_value,
            total_value,
            status,
            delivery,
            phone,
            address,
            notes,
            payment_method,
            payment_status,
            1 if inventory_locked else 0,
            timestamp,
            timestamp,
        ),
    )
    upsert_customer(db, shop_id, customer, customer_email, phone, total_value)
    add_notification(
        db,
        shop_id,
        "ORDER",
        "#dbeafe",
        "New order received",
        f"{customer} ordered {items_text} - ${total_value:.2f}",
        "orders",
    )
    return order_id


def get_discount_code_for_shop(db, shop_id, code):
    return db.execute(
        """
        SELECT * FROM discount_codes
        WHERE shop_id = ? AND UPPER(code) = ? AND active = 1
        """,
        (shop_id, (code or "").strip().upper()),
    ).fetchone()


def compute_discount_amount(subtotal, discount_percent):
    subtotal_value = max(round(safe_float(subtotal, 0), 2), 0)
    percent = max(min(safe_float(discount_percent, 0), 100), 0)
    return round(subtotal_value * (percent / 100.0), 2)


def reserve_inventory_for_items(db, shop_id, items_details):
    for item in items_details:
        product_id = item.get("productId")
        quantity = safe_int(item.get("quantity"), 0)
        if not product_id or quantity <= 0:
            continue
        product = db.execute(
            "SELECT id, name, stock_quantity, in_stock FROM products WHERE id = ? AND shop_id = ?",
            (product_id, shop_id),
        ).fetchone()
        if not product:
            raise ValueError("One or more products are no longer available")
        if not int(product["in_stock"] or 0) or safe_int(product["stock_quantity"], 0) < quantity:
            raise ValueError(f"{product['name']} is out of stock")
        new_qty = max(safe_int(product["stock_quantity"], 0) - quantity, 0)
        db.execute(
            "UPDATE products SET stock_quantity = ?, in_stock = ?, updated_at = ? WHERE id = ?",
            (new_qty, 1 if new_qty > 0 else 0, now_string(), product_id),
        )


def restock_inventory_for_items(db, shop_id, items_details):
    for item in items_details:
        product_id = item.get("productId")
        quantity = safe_int(item.get("quantity"), 0)
        if not product_id or quantity <= 0:
            continue
        product = db.execute(
            "SELECT id, stock_quantity FROM products WHERE id = ? AND shop_id = ?",
            (product_id, shop_id),
        ).fetchone()
        if not product:
            continue
        new_qty = max(safe_int(product["stock_quantity"], 0) + quantity, 0)
        db.execute(
            "UPDATE products SET stock_quantity = ?, in_stock = ?, updated_at = ? WHERE id = ?",
            (new_qty, 1 if new_qty > 0 else 0, now_string(), product_id),
        )


def order_is_confirmation_eligible(status):
    try:
        status_index = ORDER_STATUSES.index(status)
        return status_index >= ORDER_STATUSES.index("Confirmed") and status != "Cancelled"
    except ValueError:
        return status == "Confirmed"


def smtp_email_enabled():
    return bool(SMTP_HOST and SMTP_FROM_EMAIL)


def razorpay_live_mode_enabled():
    key_id = (RAZORPAY_KEY_ID or "").strip()
    key_secret = (RAZORPAY_KEY_SECRET or "").strip()
    if key_id in RAZORPAY_PLACEHOLDER_KEY_IDS:
        return False
    if key_secret in RAZORPAY_PLACEHOLDER_SECRETS:
        return False
    return bool(key_id and key_secret)


def build_mock_razorpay_order(amount, currency):
    return {
        "success": True,
        "razorpay_order_id": f"order_mock_{uuid.uuid4().hex[:12]}",
        "amount": int(round(float(amount) * 100)),
        "currency": currency,
        "key_id": "rzp_test_DEMO",
    }


def build_public_base_url():
    if APP_BASE_URL:
        return APP_BASE_URL
    if has_request_context():
        return request.host_url.rstrip("/")
    return f"http://127.0.0.1:{PORT}"


def send_email_message(to_email, subject, text_content, html_content=""):
    if not smtp_email_enabled():
        return {"sent": False, "reason": "SMTP email is not configured"}

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((SMTP_FROM_NAME, SMTP_FROM_EMAIL))
    message["To"] = to_email
    if SMTP_REPLY_TO:
        message["Reply-To"] = SMTP_REPLY_TO
    message.set_content(text_content)
    if html_content:
        message.add_alternative(html_content, subtype="html")

    context = ssl.create_default_context()
    try:
        if SMTP_USE_SSL:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT, context=context) as smtp:
                if SMTP_USERNAME:
                    smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as smtp:
                smtp.ehlo()
                if SMTP_USE_TLS:
                    smtp.starttls(context=context)
                    smtp.ehlo()
                if SMTP_USERNAME:
                    smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
                smtp.send_message(message)
    except Exception as exc:
        print(f"[email] Failed to send confirmation email to {to_email}: {exc}")
        return {"sent": False, "reason": str(exc)}
    return {"sent": True}


def fetch_order_email_context(db, order_id):
    return db.execute(
        """
        SELECT
            o.*,
            s.name AS shop_name,
            s.subdomain AS shop_subdomain,
            s.contact_email AS shop_contact_email,
            s.contact_phone AS shop_contact_phone
        FROM orders o
        LEFT JOIN shops s ON s.id = o.shop_id
        WHERE o.id = ?
        """,
        (order_id,),
    ).fetchone()


def build_confirmation_email(order_row):
    customer_name = (order_row["customer"] or "Customer").strip() or "Customer"
    shop_name = (order_row["shop_name"] or "Virtual Shop").strip() or "Virtual Shop"
    subtotal = safe_float(order_row["subtotal"] if "subtotal" in order_row.keys() else order_row["total"], 0)
    discount_amount = safe_float(order_row["discount_amount"] if "discount_amount" in order_row.keys() else 0, 0)
    delivery_fee = safe_float(order_row["delivery_fee"] if "delivery_fee" in order_row.keys() else 0, 0)
    total = safe_float(order_row["total"], 0)
    items = load_json(order_row["items_json"], [])
    payment_method = (order_row["payment_method"] or "pending").strip()
    payment_status = (order_row["payment_status"] or "pending").strip()
    shop_url = build_public_base_url()
    if order_row["shop_subdomain"]:
        shop_url = f"{shop_url}/store/{order_row['shop_subdomain']}"

    if payment_status == "paid":
        payment_line = f"Payment received via {payment_method.upper()}."
    elif payment_status == "cod_pending":
        payment_line = "Payment will be collected on delivery."
    else:
        payment_line = f"Payment status: {payment_status}."

    if items:
        item_lines = [
            f"- {item.get('name') or 'Item'} x{safe_int(item.get('quantity'), 1)}: ${safe_float(item.get('lineTotal'), 0):.2f}"
            for item in items
        ]
        items_html = "".join(
            f"""
            <tr>
              <td style="padding:8px 0;border-bottom:1px solid #e5e7eb">{html_escape(item.get('name') or 'Item')}</td>
              <td style="padding:8px 0;border-bottom:1px solid #e5e7eb;text-align:center">{safe_int(item.get('quantity'), 1)}</td>
              <td style="padding:8px 0;border-bottom:1px solid #e5e7eb;text-align:right">${safe_float(item.get('lineTotal'), 0):.2f}</td>
            </tr>
            """
            for item in items
        )
    else:
        item_lines = [f"- {order_row['items']}"]
        items_html = f"""
        <tr>
          <td style="padding:8px 0;border-bottom:1px solid #e5e7eb" colspan="3">{html_escape(order_row['items'])}</td>
        </tr>
        """

    subject = f"Order {order_row['id']} confirmed by {shop_name}"
    text_content = "\n".join(
        [
            f"Hi {customer_name},",
            "",
            f"Your order {order_row['id']} with {shop_name} has been confirmed.",
            payment_line,
            "",
            "Order summary:",
            *item_lines,
            "",
            f"Subtotal: ${subtotal:.2f}",
            f"Discount: ${discount_amount:.2f}",
            f"Delivery fee: ${delivery_fee:.2f}",
            f"Total: ${total:.2f}",
            "",
            f"Delivery type: {order_row['delivery']}",
            f"Delivery address: {order_row['address'] or 'Not provided'}",
            f"Track from: {shop_url}",
            f"Use order ID {order_row['id']} with your phone/email to track the order.",
            "",
            f"Need help? Reply to {(order_row['shop_contact_email'] or SMTP_FROM_EMAIL)}.",
            "",
            f"Thanks,\n{shop_name}",
        ]
    )
    html_content = f"""
    <div style="font-family:Arial,sans-serif;background:#f8fafc;padding:24px;color:#111827">
      <div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:16px;overflow:hidden">
        <div style="padding:24px 24px 18px;background:#111827;color:#ffffff">
          <div style="font-size:12px;letter-spacing:.08em;text-transform:uppercase;opacity:.75">Order confirmed</div>
          <h1 style="margin:10px 0 0;font-size:24px;line-height:1.3">Your order {html_escape(order_row['id'])} is confirmed</h1>
          <p style="margin:12px 0 0;color:#d1d5db;font-size:14px">{html_escape(payment_line)}</p>
        </div>
        <div style="padding:24px">
          <p style="margin:0 0 16px;font-size:15px">Hi {html_escape(customer_name)}, thanks for ordering from <strong>{html_escape(shop_name)}</strong>.</p>
          <table style="width:100%;border-collapse:collapse;font-size:14px;margin-bottom:18px">
            <thead>
              <tr>
                <th style="text-align:left;padding-bottom:8px;border-bottom:1px solid #e5e7eb">Item</th>
                <th style="text-align:center;padding-bottom:8px;border-bottom:1px solid #e5e7eb">Qty</th>
                <th style="text-align:right;padding-bottom:8px;border-bottom:1px solid #e5e7eb">Total</th>
              </tr>
            </thead>
            <tbody>{items_html}</tbody>
          </table>
          <div style="background:#f8fafc;border-radius:12px;padding:16px;margin-bottom:18px">
            <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>Subtotal</span><strong>${subtotal:.2f}</strong></div>
            <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>Discount</span><strong>${discount_amount:.2f}</strong></div>
            <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>Delivery fee</span><strong>${delivery_fee:.2f}</strong></div>
            <div style="display:flex;justify-content:space-between;font-size:16px"><span>Total</span><strong>${total:.2f}</strong></div>
          </div>
          <div style="font-size:14px;line-height:1.7;color:#374151">
            <div><strong>Delivery type:</strong> {html_escape(order_row['delivery'])}</div>
            <div><strong>Delivery address:</strong> {html_escape(order_row['address'] or 'Not provided')}</div>
            <div><strong>Track your order:</strong> <a href="{html_escape(shop_url)}" style="color:#2563eb">{html_escape(shop_url)}</a></div>
            <div><strong>Tracking tip:</strong> Use order ID {html_escape(order_row['id'])} with your phone or email on the track-order form.</div>
          </div>
        </div>
        <div style="padding:18px 24px;background:#f8fafc;border-top:1px solid #e5e7eb;font-size:13px;color:#6b7280">
          Need help? Reply to {html_escape(order_row['shop_contact_email'] or SMTP_FROM_EMAIL)}.
        </div>
      </div>
    </div>
    """
    return subject, text_content, html_content


def send_order_confirmation_if_needed(db, order_id, force=False):
    order_row = fetch_order_email_context(db, order_id)
    if not order_row:
        return {"sent": False, "reason": "Order not found"}

    if not order_is_confirmation_eligible(order_row["status"]):
        return {"sent": False, "reason": "Confirmation email can only be sent after the order is confirmed"}

    customer_email = (order_row["customer_email"] or "").strip()
    if not customer_email:
        db.execute(
            "UPDATE orders SET confirmation_email_error = ? WHERE id = ?",
            ("No customer email is available for this order", order_id),
        )
        return {"sent": False, "reason": "This order does not have a customer email address"}

    if order_row["confirmation_email_sent_at"] and not force:
        return {"sent": False, "reason": "Confirmation email already sent", "sent_at": order_row["confirmation_email_sent_at"]}

    if not smtp_email_enabled():
        db.execute(
            "UPDATE orders SET confirmation_email_error = ? WHERE id = ?",
            ("SMTP email is not configured", order_id),
        )
        return {"sent": False, "reason": "SMTP email is not configured"}

    subject, text_content, html_content = build_confirmation_email(order_row)
    result = send_email_message(customer_email, subject, text_content, html_content)
    if result["sent"]:
        sent_at = now_string()
        db.execute(
            "UPDATE orders SET confirmation_email_sent_at = ?, confirmation_email_error = '' WHERE id = ?",
            (sent_at, order_id),
        )
        add_notification(
            db,
            order_row["shop_id"],
            "MAIL",
            "#ecfccb",
            "Confirmation email sent",
            f"Order {order_id} email sent to {customer_email}",
            "orders",
        )
        return {"sent": True, "sent_at": sent_at, "to": customer_email}

    db.execute(
        "UPDATE orders SET confirmation_email_error = ? WHERE id = ?",
        (result["reason"], order_id),
    )
    add_notification(
        db,
        order_row["shop_id"],
        "MAIL",
        "#fee2e2",
        "Confirmation email failed",
        f"Order {order_id} email could not be sent to {customer_email}",
        "orders",
    )
    return {"sent": False, "reason": result["reason"], "to": customer_email}


def order_items_to_text(items_details):
    return ", ".join(
        f"{item.get('name', 'Item')} x{safe_int(item.get('quantity'), 1)}"
        for item in (items_details or [])
    )


def seed_demo_data(db):
    if db.execute("SELECT id FROM users WHERE email = ?", ("owner@burgerhouse.com",)).fetchone():
        return

    burger_user = create_user(db, "owner@burgerhouse.com", "burger123", "Priya", "Sharma", "+91 98765 43210")
    pizza_user = create_user(db, "owner@pizzapalace.com", "pizza123", "Marco", "Rossi", "+91 90000 00001")
    sushi_user = create_user(db, "owner@sushizen.com", "sushi123", "Aiko", "Tanaka", "+91 90000 00002")
    bake_user = create_user(db, "owner@bakebloom.com", "bake123", "Meera", "Kapoor", "+91 90000 00003")

    burger_shop = create_shop(
        db,
        burger_user,
        "Burger House",
        "BURGER",
        "Flame-grilled, always fresh",
        "fastfood",
        "#dc2626",
        "burgerhouse",
        template="warm",
        plan="pro",
        delivery_types=["FOOD", "INSTANT"],
    )
    pizza_shop = create_shop(
        db,
        pizza_user,
        "Pizza Palace",
        "PIZZA",
        "Stone-baked classics and comfort food",
        "italian",
        "#f59e0b",
        "pizzapalace",
        template="bold",
        plan="pro",
        delivery_types=["FOOD", "INSTANT"],
    )
    sushi_shop = create_shop(
        db,
        sushi_user,
        "Sushi Zen",
        "SUSHI",
        "Fresh rolls, ramen, and Japanese favorites",
        "japanese",
        "#0f766e",
        "sushizen",
        template="minimal",
        plan="pro",
        delivery_types=["FOOD", "SCHEDULED"],
    )
    bake_shop = create_shop(
        db,
        bake_user,
        "Bake & Bloom",
        "BAKERY",
        "Breads, desserts, and cafe treats baked daily",
        "bakery",
        "#8b5cf6",
        "bakebloom",
        template="pastel",
        plan="starter",
        delivery_types=["FOOD"],
    )

    for row in [
        ("Classic Burger", 9.99, "BURGER", "FOOD", "Juicy beef patty with lettuce, tomato, and special sauce", "15% OFF", 1),
        ("Cheeseburger Deluxe", 12.99, "CHEESE", "FOOD", "Double cheese, pickles, and caramelized onions", "", 1),
        ("Crispy Chicken", 11.50, "CHICKEN", "FOOD", "Southern fried fillet with crunchy slaw", "", 1),
        ("Loaded Fries", 4.99, "FRIES", "FOOD", "Skin-on fries with melty cheese sauce", "17% OFF", 1),
        ("Chocolate Shake", 5.99, "SHAKE", "FOOD", "Belgian chocolate shake", "14% OFF", 1),
        ("House Sauce 250ml", 8.99, "SAUCE", "INSTANT", "Secret recipe bottle for home", "18% OFF", 1),
    ]:
        create_product(db, burger_shop, *row)

    for row in [
        ("Margherita Pizza", 13.99, "PIZZA", "FOOD", "San Marzano sauce, mozzarella, basil", "20% OFF", 1),
        ("Pepperoni Pizza", 14.99, "PEPPERONI", "FOOD", "Classic pepperoni and mozzarella", "17% OFF", 1),
        ("Fettuccine Alfredo", 15.99, "PASTA", "FOOD", "Creamy alfredo with parmesan", "16% OFF", 1),
        ("Pizza Gift Card $25", 22.99, "GIFT", "INSTANT", "Digital gift card delivered instantly", "8% OFF", 1),
    ]:
        create_product(db, pizza_shop, *row)

    for row in [
        ("Dragon Roll", 15.99, "DRAGON", "FOOD", "Avocado, eel sauce, tempura crunch", "12% OFF", 1),
        ("Salmon Nigiri", 18.99, "SALMON", "FOOD", "Fresh salmon over seasoned rice", "17% OFF", 1),
        ("Spicy Tuna Roll", 16.99, "TUNA", "FOOD", "Spicy tuna with cucumber and sesame", "15% OFF", 1),
        ("Japanese Tea Set", 29.99, "TEA", "SCHEDULED", "Ceramic tea service shipped with care", "25% OFF", 1),
    ]:
        create_product(db, sushi_shop, *row)

    for row in [
        ("Almond Croissant", 4.99, "CROISSANT", "FOOD", "Buttery pastry with almond cream", "17% OFF", 1),
        ("Focaccia Bread", 6.99, "BREAD", "FOOD", "Olive oil focaccia, baked fresh", "18% OFF", 1),
        ("Tiramisu Slice", 7.99, "CAKE", "FOOD", "Coffee-soaked sponge with mascarpone", "20% OFF", 1),
        ("Matcha Latte", 4.49, "LATTE", "FOOD", "Cafe-style ceremonial matcha latte", "18% OFF", 1),
    ]:
        create_product(db, bake_shop, *row)

    for customer, items, total, status, delivery, phone, address, notes, method, payment_status in [
        ("Rahul S.", "Classic Burger x2", 22.98, "Delivered", "FOOD", "98765 43210", "12 MG Road", "", "upi", "paid"),
        ("Priya M.", "Cheeseburger Deluxe", 12.99, "Preparing", "FOOD", "98711 22334", "45 Jubilee Hills", "", "pending", "pending"),
        ("Arjun K.", "Loaded Fries, Chocolate Shake", 10.98, "Out for delivery", "FOOD", "98700 11223", "7 Film Nagar", "", "cod", "cod_pending"),
        ("Sneha R.", "Crispy Chicken x3", 34.50, "Confirmed", "FOOD", "98788 55667", "3 Gachibowli", "", "card", "paid"),
        ("Dev P.", "House Sauce 250ml x2", 17.98, "Delivered", "INSTANT", "98722 33445", "Digital Goods", "", "wallet", "paid"),
        ("Anita V.", "Classic Burger", 9.99, "Cancelled", "FOOD", "98733 44556", "22 Kondapur", "", "pending", "pending"),
    ]:
        create_order_record(
            db,
            burger_shop,
            customer,
            items,
            total,
            delivery,
            phone=phone,
            address=address,
            notes=notes,
            payment_method=method,
            payment_status=payment_status,
            status=status,
        )

    for name, email, orders, spent, last_order in [
        ("Rahul Sharma", "rahul@email.com", 12, 218.40, "2026-04-01 12:00:00"),
        ("Priya Mehta", "priya@email.com", 8, 134.50, "2026-04-03 18:30:00"),
        ("Arjun Kumar", "arjun@email.com", 6, 89.20, "2026-04-05 14:15:00"),
        ("Sneha Reddy", "sneha@email.com", 21, 378.80, "2026-04-07 20:45:00"),
    ]:
        db.execute(
            """
            INSERT INTO customers (
                id, shop_id, name, email, phone, total_spent, order_count, last_order_at, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                burger_shop,
                name,
                email,
                "",
                spent,
                orders,
                last_order,
                now_string(),
                now_string(),
            ),
        )

    for name, offer_type, value, product, active, uses in [
        ("15% off Classic Burger", "percentage", "15", "Classic Burger", 1, 234),
        ("Bundle deal on sauce", "label", "Bundle deal", "House Sauce 250ml", 1, 89),
    ]:
        db.execute(
            """
            INSERT INTO offers (id, shop_id, name, type, value, product, active, uses, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                burger_shop,
                name,
                offer_type,
                value,
                product,
                active,
                uses,
                now_string(),
                now_string(),
            ),
        )

    for code, discount in [("WELCOME20", 20), ("BURG10", 10)]:
        db.execute(
            """
            INSERT INTO discount_codes (id, shop_id, code, discount, active, uses, created_at)
            VALUES (?, ?, ?, ?, 1, 0, ?)
            """,
            (str(uuid.uuid4()), burger_shop, code, discount, now_string()),
        )

    for icon, bg, title, body, category in [
        ("ORDER", "#dbeafe", "New order received", "Rahul S. ordered Classic Burger x2 - $22.98", "orders"),
        ("WARN", "#fef9c3", "Low stock warning", "Classic Burger is running low - only 3 portions left", "alerts"),
        ("STAR", "#dcfce7", "New 5-star review", "Sneha R: Amazing burgers, super fast delivery!", "reviews"),
        ("PAY", "#f3e8ff", "Payout processed", "$2840 transferred to your bank account", "payouts"),
    ]:
        add_notification(db, burger_shop, icon, bg, title, body, category)

    db.commit()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if legacy_schema_detected(db):
        reset_schema(db)
    db.executescript(SCHEMA)
    ensure_upload_dir()
    shop_columns = {row["name"] for row in db.execute("PRAGMA table_info(shops)").fetchall()}
    for column, ddl in [
        ("description", "ALTER TABLE shops ADD COLUMN description TEXT DEFAULT ''"),
        ("logo_url", "ALTER TABLE shops ADD COLUMN logo_url TEXT DEFAULT ''"),
        ("banner_url", "ALTER TABLE shops ADD COLUMN banner_url TEXT DEFAULT ''"),
        ("contact_email", "ALTER TABLE shops ADD COLUMN contact_email TEXT DEFAULT ''"),
        ("contact_phone", "ALTER TABLE shops ADD COLUMN contact_phone TEXT DEFAULT ''"),
        ("delivery_fee", "ALTER TABLE shops ADD COLUMN delivery_fee REAL DEFAULT 0"),
        ("rating", "ALTER TABLE shops ADD COLUMN rating REAL DEFAULT 4.8"),
    ]:
        if column not in shop_columns:
            db.execute(ddl)
    product_columns = {row["name"] for row in db.execute("PRAGMA table_info(products)").fetchall()}
    product_stock_migrated = False
    for column, ddl in [
        ("image_url", "ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''"),
        ("category", "ALTER TABLE products ADD COLUMN category TEXT DEFAULT ''"),
        ("stock_quantity", "ALTER TABLE products ADD COLUMN stock_quantity INTEGER DEFAULT 0"),
        ("in_stock", "ALTER TABLE products ADD COLUMN in_stock INTEGER DEFAULT 1"),
    ]:
        if column not in product_columns:
            db.execute(ddl)
            if column in {"stock_quantity", "in_stock"}:
                product_stock_migrated = True
    if product_stock_migrated:
        db.execute("UPDATE products SET stock_quantity = 25, in_stock = 1 WHERE active = 1")
    order_columns = {row["name"] for row in db.execute("PRAGMA table_info(orders)").fetchall()}
    for column, ddl in [
        ("items_json", "ALTER TABLE orders ADD COLUMN items_json TEXT DEFAULT '[]'"),
        ("subtotal", "ALTER TABLE orders ADD COLUMN subtotal REAL DEFAULT 0"),
        ("discount_code", "ALTER TABLE orders ADD COLUMN discount_code TEXT DEFAULT ''"),
        ("discount_amount", "ALTER TABLE orders ADD COLUMN discount_amount REAL DEFAULT 0"),
        ("delivery_fee", "ALTER TABLE orders ADD COLUMN delivery_fee REAL DEFAULT 0"),
        ("inventory_locked", "ALTER TABLE orders ADD COLUMN inventory_locked INTEGER DEFAULT 1"),
        ("confirmation_email_sent_at", "ALTER TABLE orders ADD COLUMN confirmation_email_sent_at TEXT DEFAULT ''"),
        ("confirmation_email_error", "ALTER TABLE orders ADD COLUMN confirmation_email_error TEXT DEFAULT ''"),
    ]:
        if column not in order_columns:
            db.execute(ddl)
    checkout_columns = {row["name"] for row in db.execute("PRAGMA table_info(marketplace_checkouts)").fetchall()}
    for column, ddl in [
        ("coupon_code", "ALTER TABLE marketplace_checkouts ADD COLUMN coupon_code TEXT DEFAULT ''"),
        ("discount_amount", "ALTER TABLE marketplace_checkouts ADD COLUMN discount_amount REAL DEFAULT 0"),
    ]:
        if column not in checkout_columns:
            db.execute(ddl)
    seed_demo_data(db)
    db.commit()
    db.close()


def create_session(user_id):
    token = secrets.token_urlsafe(32)
    get_db().execute(
        """
        INSERT INTO sessions (token, user_id, expires_at, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (token, user_id, (utc_now() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"), now_string()),
    )
    get_db().commit()
    return token


def create_marketplace_customer(db, email, password, name, phone=""):
    customer_id = str(uuid.uuid4())
    timestamp = now_string()
    hashed_pwd = generate_password_hash(password)
    db.execute(
        """
        INSERT INTO marketplace_customers (id, email, password, name, phone, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (customer_id, email.lower(), hashed_pwd, name, phone, timestamp, timestamp),
    )
    return customer_id


def create_marketplace_session(customer_id):
    token = secrets.token_urlsafe(32)
    get_db().execute(
        """
        INSERT INTO marketplace_sessions (token, customer_id, expires_at, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (token, customer_id, (utc_now() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"), now_string()),
    )
    get_db().commit()
    return token


def get_user_from_token(token):
    if not token:
        return None
    db = get_db()
    session = db.execute(
        "SELECT user_id, expires_at FROM sessions WHERE token = ?",
        (token,),
    ).fetchone()
    if not session:
        return None
    if parse_db_datetime(session["expires_at"]) < utc_now():
        db.execute("DELETE FROM sessions WHERE token = ?", (token,))
        db.commit()
        return None
    return db.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()


def get_marketplace_customer_from_token(token):
    if not token:
        return None
    db = get_db()
    session = db.execute(
        "SELECT customer_id, expires_at FROM marketplace_sessions WHERE token = ?",
        (token,),
    ).fetchone()
    if not session:
        return None
    if parse_db_datetime(session["expires_at"]) < utc_now():
        db.execute("DELETE FROM marketplace_sessions WHERE token = ?", (token,))
        db.commit()
        return None
    return db.execute("SELECT * FROM marketplace_customers WHERE id = ?", (session["customer_id"],)).fetchone()


def get_marketplace_customer_from_request():
    token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    customer = get_marketplace_customer_from_token(token)
    if customer:
        g.market_customer = customer
        g.market_token = token
    return customer


def auth_required(route):
    @wraps(route)
    def wrapper(*args, **kwargs):
        token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
        user = get_user_from_token(token)
        if not user:
            return json_error("Authentication required", 401)
        g.current_user = user
        g.current_token = token
        return route(*args, **kwargs)

    return wrapper


def marketplace_auth_required(route):
    @wraps(route)
    def wrapper(*args, **kwargs):
        customer = get_marketplace_customer_from_request()
        if not customer:
            return json_error("Authentication required", 401)
        return route(*args, **kwargs)

    return wrapper


def serialize_user(row):
    full_name = f"{row['first_name']} {row['last_name']}".strip()
    return {
        "id": row["id"],
        "email": row["email"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "phone": row["phone"],
        "name": full_name,
    }


def serialize_shop(row):
    delivery_types = load_json(row["delivery_types"], [])
    hours = load_json(row["hours"], {})
    closed_days = load_json(row["closed_days"], {})
    delivery_settings = {
        "zone": row["delivery_zone"],
        "minOrder": row["min_order"],
        "prepTime": row["prep_time"],
        "maxOrders": row["max_orders"],
        "deliveryFee": safe_float(row["delivery_fee"] if "delivery_fee" in row.keys() else 0, 0),
    }
    return {
        "id": row["id"],
        "userId": row["user_id"],
        "name": row["name"],
        "shopName": row["name"],
        "emoji": row["emoji"],
        "shopEmoji": row["emoji"],
        "tagline": row["tagline"],
        "description": row["description"] if "description" in row.keys() else "",
        "category": row["category"],
        "color": row["color"],
        "subdomain": row["subdomain"],
        "logo_url": row["logo_url"] if "logo_url" in row.keys() else "",
        "logoUrl": row["logo_url"] if "logo_url" in row.keys() else "",
        "banner_url": row["banner_url"] if "banner_url" in row.keys() else "",
        "bannerUrl": row["banner_url"] if "banner_url" in row.keys() else "",
        "contact_email": row["contact_email"] if "contact_email" in row.keys() else "",
        "contactEmail": row["contact_email"] if "contact_email" in row.keys() else "",
        "contact_phone": row["contact_phone"] if "contact_phone" in row.keys() else "",
        "contactPhone": row["contact_phone"] if "contact_phone" in row.keys() else "",
        "template": row["template"],
        "plan": row["plan"],
        "deliveryTypes": delivery_types,
        "hours": hours,
        "closedDays": closed_days,
        "deliverySettings": delivery_settings,
        "rating": safe_float(row["rating"] if "rating" in row.keys() else 4.8, 4.8),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_product(row):
    return {
        "id": row["id"],
        "shop_id": row["shop_id"],
        "shopId": row["shop_id"],
        "name": row["name"],
        "price": float(row["price"]),
        "emoji": row["emoji"],
        "image_url": row["image_url"] if "image_url" in row.keys() else "",
        "imageUrl": row["image_url"] if "image_url" in row.keys() else "",
        "category": row["category"] if "category" in row.keys() else "",
        "delivery": row["delivery"],
        "description": row["description"],
        "offer": row["offer"],
        "stock_quantity": safe_int(row["stock_quantity"] if "stock_quantity" in row.keys() else 0, 0),
        "stockQuantity": safe_int(row["stock_quantity"] if "stock_quantity" in row.keys() else 0, 0),
        "in_stock": bool(row["in_stock"]) if "in_stock" in row.keys() else True,
        "inStock": bool(row["in_stock"]) if "in_stock" in row.keys() else True,
        "active": bool(row["active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_order(row):
    return {
        "id": row["id"],
        "shopId": row["shop_id"] if "shop_id" in row.keys() else "",
        "customer": row["customer"],
        "c": row["customer"],
        "customer_email": row["customer_email"],
        "items": row["items"],
        "i": row["items"],
        "items_json": load_json(row["items_json"], []) if "items_json" in row.keys() else [],
        "itemsJson": load_json(row["items_json"], []) if "items_json" in row.keys() else [],
        "subtotal": safe_float(row["subtotal"] if "subtotal" in row.keys() else row["total"], 0),
        "discount_code": row["discount_code"] if "discount_code" in row.keys() else "",
        "discountCode": row["discount_code"] if "discount_code" in row.keys() else "",
        "discount_amount": safe_float(row["discount_amount"] if "discount_amount" in row.keys() else 0, 0),
        "discountAmount": safe_float(row["discount_amount"] if "discount_amount" in row.keys() else 0, 0),
        "delivery_fee": safe_float(row["delivery_fee"] if "delivery_fee" in row.keys() else 0, 0),
        "deliveryFee": safe_float(row["delivery_fee"] if "delivery_fee" in row.keys() else 0, 0),
        "total": float(row["total"]),
        "t": f"${float(row['total']):.2f}",
        "status": row["status"],
        "s": row["status"],
        "delivery": row["delivery"],
        "dt": row["delivery"],
        "phone": row["phone"],
        "address": row["address"],
        "notes": row["notes"],
        "payment_method": row["payment_method"],
        "paymentMethod": row["payment_method"],
        "payment_status": row["payment_status"],
        "paymentStatus": row["payment_status"],
        "payment_id": row["payment_id"],
        "razorpay_order_id": row["razorpay_order_id"],
        "inventoryLocked": bool(row["inventory_locked"]) if "inventory_locked" in row.keys() else True,
        "confirmation_email_sent_at": row["confirmation_email_sent_at"] if "confirmation_email_sent_at" in row.keys() else "",
        "confirmationEmailSentAt": row["confirmation_email_sent_at"] if "confirmation_email_sent_at" in row.keys() else "",
        "confirmation_email_error": row["confirmation_email_error"] if "confirmation_email_error" in row.keys() else "",
        "confirmationEmailError": row["confirmation_email_error"] if "confirmation_email_error" in row.keys() else "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "ago": time_ago(row["created_at"]),
    }


def serialize_customer(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "n": row["name"],
        "email": row["email"],
        "e": row["email"],
        "phone": row["phone"],
        "total_spent": float(row["total_spent"]),
        "order_count": int(row["order_count"]),
        "orders": int(row["order_count"]),
        "spent": f"${float(row['total_spent']):.2f}",
        "last": time_ago(row["last_order_at"]) if row["last_order_at"] else "-",
        "last_order_at": row["last_order_at"],
    }


def serialize_marketplace_customer(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "phone": row["phone"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_offer(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "type": row["type"],
        "value": row["value"],
        "product": row["product"],
        "active": bool(row["active"]),
        "uses": int(row["uses"]),
        "created_at": row["created_at"],
    }


def serialize_discount_code(row):
    return {
        "id": row["id"],
        "code": row["code"],
        "discount": float(row["discount"]),
        "active": bool(row["active"]),
        "uses": int(row["uses"]),
        "created_at": row["created_at"],
    }


def serialize_notification(row):
    return {
        "id": row["id"],
        "icon": row["icon"],
        "ico": row["icon"],
        "bg": row["bg"],
        "title": row["title"],
        "t": row["title"],
        "body": row["body"],
        "s": row["body"],
        "unread": bool(row["unread"]),
        "category": row["category"],
        "time": time_ago(row["created_at"]),
        "ago": time_ago(row["created_at"]),
        "created_at": row["created_at"],
    }


def delivery_sort_value(delivery):
    return {"FOOD": 0, "INSTANT": 1, "SCHEDULED": 2}.get((delivery or "").upper(), 99)


def delivery_label(delivery):
    return {
        "FOOD": "Food delivery",
        "INSTANT": "Express delivery",
        "SCHEDULED": "Standard shipping",
    }.get((delivery or "").upper(), (delivery or "Delivery").title())


def serialize_marketplace_product(row):
    data = serialize_product(row)
    data.update(
        {
            "shopId": row["shop_id"],
            "shopName": row["shop_name"],
            "shopSubdomain": row["shop_subdomain"],
            "shopCategory": row["shop_category"],
            "shopColor": row["shop_color"],
            "shopEmoji": row["shop_emoji"],
            "shopTagline": row["shop_tagline"],
            "shopDescription": row["shop_description"] if "shop_description" in row.keys() else "",
            "shopLogoUrl": row["shop_logo_url"] if "shop_logo_url" in row.keys() else "",
            "shopBannerUrl": row["shop_banner_url"] if "shop_banner_url" in row.keys() else "",
            "shopContactPhone": row["shop_contact_phone"] if "shop_contact_phone" in row.keys() else "",
            "shopContactEmail": row["shop_contact_email"] if "shop_contact_email" in row.keys() else "",
            "shopDeliveryFee": safe_float(row["shop_delivery_fee"] if "shop_delivery_fee" in row.keys() else 0, 0),
            "shopRating": safe_float(row["shop_rating"] if "shop_rating" in row.keys() else 4.8, 4.8),
            "shopPopularity": safe_int(row["shop_order_count"] if "shop_order_count" in row.keys() else 0, 0),
            "category": row["category"] if "category" in row.keys() and row["category"] else row["shop_category"],
            "deliveryLabel": delivery_label(row["delivery"]),
        }
    )
    return data


def serialize_marketplace_order(row):
    data = serialize_order(row)
    data.update(
        {
            "shopName": row["shop_name"],
            "shopSubdomain": row["shop_subdomain"],
            "shopColor": row["shop_color"],
            "shopEmoji": row["shop_emoji"],
        }
    )
    return data


def serialize_marketplace_checkout(row):
    return {
        "id": row["id"],
        "customerId": row["customer_id"],
        "customerName": row["customer_name"],
        "customerEmail": row["customer_email"],
        "phone": row["phone"],
        "address": row["address"],
        "notes": row["notes"],
        "items": load_json(row["items_json"], []),
        "orderIds": load_json(row["order_ids"], []),
        "deliveryGroups": load_json(row["delivery_groups"], []),
        "couponCode": row["coupon_code"] if "coupon_code" in row.keys() else "",
        "discountAmount": safe_float(row["discount_amount"] if "discount_amount" in row.keys() else 0, 0),
        "total": float(row["total"]),
        "paymentMethod": row["payment_method"],
        "paymentStatus": row["payment_status"],
        "paymentId": row["payment_id"],
        "razorpayOrderId": row["razorpay_order_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_shop_for_user(user_id):
    return get_db().execute("SELECT * FROM shops WHERE user_id = ?", (user_id,)).fetchone()


def get_shop_by_subdomain(subdomain):
    return get_db().execute("SELECT * FROM shops WHERE subdomain = ?", (subdomain,)).fetchone()


def get_shop_by_id(shop_id):
    return get_db().execute("SELECT * FROM shops WHERE id = ?", (shop_id,)).fetchone()


def ensure_unique_subdomain(name):
    base = slugify(name)
    candidate = base
    suffix = 1
    while get_db().execute("SELECT id FROM shops WHERE subdomain = ?", (candidate,)).fetchone():
        candidate = f"{base}{suffix}"
        suffix += 1
    return candidate


def infer_request_shop(payload):
    shop_id = (payload.get("shop_id") or "").strip()
    if shop_id:
        shop = get_shop_by_id(shop_id)
        if shop:
            return shop

    subdomain = (payload.get("subdomain") or payload.get("shop") or "").strip()
    if subdomain:
        shop = get_shop_by_subdomain(subdomain)
        if shop:
            return shop

    referer = request.headers.get("Referer", "")
    if referer:
        parsed = urlparse.urlparse(referer)
        query = urlparse.parse_qs(parsed.query)
        for key in ("shop", "subdomain"):
            if query.get(key):
                shop = get_shop_by_subdomain(query[key][0])
                if shop:
                    return shop
        if "/store/" in parsed.path:
            guess = parsed.path.split("/store/")[-1].split("/")[0]
            if guess and guess != "store.html":
                shop = get_shop_by_subdomain(guess)
                if shop:
                    return shop

    token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    user = get_user_from_token(token)
    if user:
        return get_shop_for_user(user["id"])
    return None


def build_payment_summary(shop_id):
    db = get_db()
    total_online_revenue = db.execute(
        "SELECT COALESCE(SUM(total), 0) AS value FROM orders WHERE shop_id = ? AND payment_status = 'paid'",
        (shop_id,),
    ).fetchone()["value"]
    cod_orders = db.execute(
        "SELECT COUNT(*) AS value FROM orders WHERE shop_id = ? AND payment_method = 'cod'",
        (shop_id,),
    ).fetchone()["value"]
    pending_cod = db.execute(
        "SELECT COUNT(*) AS value FROM orders WHERE shop_id = ? AND payment_status = 'cod_pending'",
        (shop_id,),
    ).fetchone()["value"]
    return {
        "total_online_revenue": float(total_online_revenue or 0),
        "cod_orders": int(cod_orders or 0),
        "pending_cod": int(pending_cod or 0),
    }


def build_analytics(shop_id):
    db = get_db()
    total_orders = int(
        db.execute("SELECT COUNT(*) AS value FROM orders WHERE shop_id = ?", (shop_id,)).fetchone()["value"] or 0
    )
    delivered_row = db.execute(
        "SELECT COUNT(*) AS count, COALESCE(SUM(total), 0) AS revenue FROM orders WHERE shop_id = ? AND status = 'Delivered'",
        (shop_id,),
    ).fetchone()
    cancelled = int(
        db.execute(
            "SELECT COUNT(*) AS value FROM orders WHERE shop_id = ? AND status = 'Cancelled'",
            (shop_id,),
        ).fetchone()["value"]
        or 0
    )
    total_customers = int(
        db.execute("SELECT COUNT(*) AS value FROM customers WHERE shop_id = ?", (shop_id,)).fetchone()["value"] or 0
    )
    active_products = int(
        db.execute(
            "SELECT COUNT(*) AS value FROM products WHERE shop_id = ? AND active = 1",
            (shop_id,),
        ).fetchone()["value"]
        or 0
    )
    by_type = {
        row["delivery"]: int(row["count"])
        for row in db.execute(
            "SELECT delivery, COUNT(*) AS count FROM orders WHERE shop_id = ? GROUP BY delivery",
            (shop_id,),
        ).fetchall()
    }
    by_status = {
        row["status"]: int(row["count"])
        for row in db.execute(
            "SELECT status, COUNT(*) AS count FROM orders WHERE shop_id = ? GROUP BY status",
            (shop_id,),
        ).fetchall()
    }
    recent_revenue_rows = db.execute(
        """
        SELECT date(created_at) AS day, COALESCE(SUM(total), 0) AS revenue
        FROM orders
        WHERE shop_id = ? AND status = 'Delivered'
        GROUP BY date(created_at)
        ORDER BY day DESC
        LIMIT 7
        """,
        (shop_id,),
    ).fetchall()
    recent_revenue = [{"day": row["day"], "rev": float(row["revenue"] or 0)} for row in reversed(recent_revenue_rows)]
    delivered_count = int(delivered_row["count"] or 0)
    revenue = float(delivered_row["revenue"] or 0)
    return {
        "totalOrders": total_orders,
        "revenue": revenue,
        "aov": round(revenue / delivered_count, 2) if delivered_count else 0,
        "cancelled": cancelled,
        "cancelRate": round((cancelled / total_orders) * 100, 1) if total_orders else 0,
        "totalCustomers": total_customers,
        "activeProducts": active_products,
        "byType": by_type,
        "recentRevenue": recent_revenue,
        "byStatus": by_status,
    }


def mark_order_paid(db, order_id, method, payment_id, razorpay_order_id="", razorpay_signature=""):
    order = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return None
    db.execute(
        """
        UPDATE orders
        SET payment_method = ?, payment_status = 'paid', payment_id = ?, razorpay_order_id = ?,
            razorpay_signature = ?, status = 'Confirmed', updated_at = ?
        WHERE id = ?
        """,
        (method, payment_id, razorpay_order_id, razorpay_signature, now_string(), order_id),
    )
    add_notification(
        db,
        order["shop_id"],
        "PAY",
        "#dcfce7",
        "Payment received",
        f"Order {order_id} - ${float(order['total']):.2f} paid via {method}",
        "orders",
    )
    send_order_confirmation_if_needed(db, order_id)
    return db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def create_mock_or_live_razorpay_order(amount, currency, receipt):
    if not razorpay_live_mode_enabled():
        return build_mock_razorpay_order(amount, currency)

    payload = json.dumps(
        {"amount": int(round(float(amount) * 100)), "currency": currency, "receipt": receipt}
    ).encode("utf-8")
    auth = base64.b64encode(f"{RAZORPAY_KEY_ID}:{RAZORPAY_KEY_SECRET}".encode("utf-8")).decode("utf-8")
    req = urlrequest.Request(
        "https://api.razorpay.com/v1/orders",
        data=payload,
        method="POST",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
    )
    try:
        with urlrequest.urlopen(req, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
            return {
                "success": True,
                "razorpay_order_id": data["id"],
                "amount": data["amount"],
                "currency": data["currency"],
                "key_id": RAZORPAY_KEY_ID,
            }
    except urlerror.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
            description = detail.get("error", {}).get("description", "Unable to create Razorpay order")
        except Exception:
            description = "Unable to create Razorpay order"
        if exc.code in {400, 401, 403}:
            app.logger.warning("Razorpay auth/config failed; falling back to demo mode: %s", description)
            return build_mock_razorpay_order(amount, currency)
        raise ValueError(description) from exc
    except Exception as exc:
        raise ValueError("Unable to create Razorpay order") from exc


@app.errorhandler(404)
def not_found(_error):
    if request.path.startswith("/api/"):
        return json_error("Route not found", 404)
    return send_from_directory(STATIC_DIR, "index.html")


@app.errorhandler(405)
def not_allowed(_error):
    return json_error("Method not allowed", 405)


@app.errorhandler(Exception)
def handle_exception(error):
    if isinstance(error, HTTPException):
        return error
    app.logger.exception("Unhandled error", exc_info=error)
    if request.path.startswith("/api/"):
        return json_error("Internal server error", 500)
    raise error


@app.route("/")
def root():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/marketplace")
def marketplace_page():
    return send_from_directory(STATIC_DIR, "marketplace.html")


@app.route("/store")
def store_page():
    return send_from_directory(STATIC_DIR, "store.html")


@app.route("/store/<subdomain>")
def store_page_alias(subdomain):
    return redirect(f"/static/store.html?shop={subdomain}")


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    ensure_upload_dir()
    return send_from_directory(UPLOAD_DIR, filename)


@app.route("/api/health")
def health():
    return jsonify({"success": True, "message": "Virtual Shop Builder API is running"})


@app.route("/api/marketplace/products", methods=["GET"])
def marketplace_products_route():
    query = request.args.get("q", "").strip().lower()
    category = request.args.get("category", "").strip().lower()
    delivery = request.args.get("delivery", "").strip().upper()
    sort = request.args.get("sort", "featured").strip().lower()
    min_price = safe_float(request.args.get("min_price"), 0)
    max_price_raw = request.args.get("max_price")
    sql = """
        SELECT
            p.*,
            s.name AS shop_name,
            s.subdomain AS shop_subdomain,
            s.category AS shop_category,
            s.color AS shop_color,
            s.emoji AS shop_emoji,
            s.tagline AS shop_tagline,
            s.description AS shop_description,
            s.logo_url AS shop_logo_url,
            s.banner_url AS shop_banner_url,
            s.contact_phone AS shop_contact_phone,
            s.contact_email AS shop_contact_email,
            s.delivery_fee AS shop_delivery_fee,
            s.rating AS shop_rating,
            COALESCE(shop_stats.order_count, 0) AS shop_order_count
        FROM products p
        JOIN shops s ON s.id = p.shop_id
        LEFT JOIN (
            SELECT shop_id, COUNT(*) AS order_count
            FROM orders
            GROUP BY shop_id
        ) AS shop_stats ON shop_stats.shop_id = s.id
        WHERE p.active = 1
          AND COALESCE(p.in_stock, 1) = 1
          AND COALESCE(p.stock_quantity, 0) > 0
          AND LOWER(COALESCE(s.status, 'live')) = 'live'
    """
    params = []
    if query:
        like = f"%{query}%"
        sql += """
            AND (
                LOWER(p.name) LIKE ? OR LOWER(p.description) LIKE ? OR LOWER(COALESCE(p.category, '')) LIKE ?
                OR LOWER(s.name) LIKE ? OR LOWER(s.category) LIKE ?
            )
        """
        params.extend([like, like, like, like, like])
    if category and category != "all":
        sql += " AND (LOWER(COALESCE(p.category, '')) = ? OR LOWER(s.category) = ?)"
        params.extend([category, category])
    if delivery:
        sql += " AND UPPER(p.delivery) = ?"
        params.append(delivery)
    if min_price > 0:
        sql += " AND p.price >= ?"
        params.append(min_price)
    if max_price_raw not in (None, ""):
        max_price = safe_float(max_price_raw, 0)
        if max_price > 0:
            sql += " AND p.price <= ?"
            params.append(max_price)

    if sort == "low":
        sql += " ORDER BY p.price ASC, p.updated_at DESC"
    elif sort == "high":
        sql += " ORDER BY p.price DESC, p.updated_at DESC"
    elif sort == "new":
        sql += " ORDER BY p.created_at DESC"
    elif sort == "popular":
        sql += " ORDER BY COALESCE(shop_stats.order_count, 0) DESC, p.updated_at DESC"
    elif sort == "rating":
        sql += " ORDER BY COALESCE(s.rating, 0) DESC, p.updated_at DESC"
    elif sort == "disc":
        sql += " ORDER BY CASE WHEN COALESCE(p.offer, '') != '' THEN 0 ELSE 1 END, p.updated_at DESC"
    else:
        sql += " ORDER BY CASE WHEN COALESCE(p.offer, '') != '' THEN 0 ELSE 1 END, p.updated_at DESC"

    rows = get_db().execute(sql, params).fetchall()
    products = [serialize_marketplace_product(row) for row in rows]
    shops = {}
    category_counts = {}
    delivery_counts = {}
    for product in products:
        shops[product["shopId"]] = {
            "id": product["shopId"],
            "name": product["shopName"],
            "subdomain": product["shopSubdomain"],
            "category": product["shopCategory"],
            "color": product["shopColor"],
            "emoji": product["shopEmoji"],
            "tagline": product["shopTagline"],
            "rating": product.get("shopRating", 4.8),
            "popularity": product.get("shopPopularity", 0),
        }
        category_key = product.get("category") or product["shopCategory"] or "uncategorized"
        delivery_key = product["delivery"] or "FOOD"
        category_counts[category_key] = category_counts.get(category_key, 0) + 1
        delivery_counts[delivery_key] = delivery_counts.get(delivery_key, 0) + 1

    return jsonify(
        {
            "success": True,
            "products": products,
            "shops": list(shops.values()),
            "stats": {
                "totalProducts": len(products),
                "totalShops": len(shops),
                "categoryCounts": category_counts,
                "deliveryCounts": delivery_counts,
            },
        }
    )


@app.route("/api/marketplace/auth/register", methods=["POST"])
def marketplace_auth_register():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    email = (payload.get("email") or "").strip().lower()
    password = (payload.get("password") or "").strip()
    phone = (payload.get("phone") or "").strip()
    if not name or not email or not password:
        return json_error("Name, email, and password are required")
    if len(password) < 8:
        return json_error("Password must be at least 8 characters")
    db = get_db()
    if db.execute("SELECT id FROM marketplace_customers WHERE email = ?", (email,)).fetchone():
        return json_error("Email is already registered", 409)
    customer_id = create_marketplace_customer(db, email, password, name, phone)
    db.commit()
    customer = db.execute("SELECT * FROM marketplace_customers WHERE id = ?", (customer_id,)).fetchone()
    token = create_marketplace_session(customer_id)
    return jsonify({"success": True, "token": token, "customer": serialize_marketplace_customer(customer)})


@app.route("/api/marketplace/auth/login", methods=["POST"])
def marketplace_auth_login():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    password = (payload.get("password") or "").strip()
    if not email or not password:
        return json_error("Email and password are required")
    customer = get_db().execute("SELECT * FROM marketplace_customers WHERE email = ?", (email,)).fetchone()
    if not customer or not check_password_hash(customer["password"], password):
        return json_error("Invalid email or password", 401)
    token = create_marketplace_session(customer["id"])
    return jsonify({"success": True, "token": token, "customer": serialize_marketplace_customer(customer)})


@app.route("/api/marketplace/auth/me", methods=["GET"])
@marketplace_auth_required
def marketplace_auth_me():
    return jsonify({"success": True, "customer": serialize_marketplace_customer(g.market_customer)})


@app.route("/api/marketplace/auth/logout", methods=["POST"])
def marketplace_auth_logout():
    token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    if token:
        get_db().execute("DELETE FROM marketplace_sessions WHERE token = ?", (token,))
        get_db().commit()
    return jsonify({"success": True})


@app.route("/api/marketplace/orders", methods=["GET"])
@marketplace_auth_required
def marketplace_orders_route():
    email = (g.market_customer["email"] or "").strip().lower()
    phone = (g.market_customer["phone"] or "").strip()
    clauses = []
    params = []
    if email:
        clauses.append("LOWER(o.customer_email) = ?")
        params.append(email)
    if phone:
        clauses.append("o.phone = ?")
        params.append(phone)
    if not clauses:
        return jsonify({"success": True, "orders": []})
    sql = f"""
        SELECT
            o.*,
            s.name AS shop_name,
            s.subdomain AS shop_subdomain,
            s.color AS shop_color,
            s.emoji AS shop_emoji
        FROM orders o
        JOIN shops s ON s.id = o.shop_id
        WHERE ({' OR '.join(clauses)})
        ORDER BY o.created_at DESC
    """
    rows = get_db().execute(sql, params).fetchall()
    return jsonify({"success": True, "orders": [serialize_marketplace_order(row) for row in rows]})


@app.route("/api/auth/register", methods=["POST"])
def auth_register():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    password = (payload.get("password") or "").strip()
    first_name = (payload.get("firstName") or "").strip()
    last_name = (payload.get("lastName") or "").strip()
    phone = (payload.get("phone") or "").strip()
    if not email or not password or not first_name:
        return json_error("Email, password, and first name are required")
    if len(password) < 8:
        return json_error("Password must be at least 8 characters")
    db = get_db()
    if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
        return json_error("Email is already registered", 409)
    user_id = create_user(db, email, password, first_name, last_name, phone)
    db.commit()
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    token = create_session(user_id)
    return jsonify({"success": True, "token": token, "user": serialize_user(user), "hasShop": False})


@app.route("/api/auth/login", methods=["POST"])
@app.route("/api/login", methods=["POST"])
def auth_login():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    password = (payload.get("password") or "").strip()
    if not email or not password:
        return json_error("Email and password are required")
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not user or not check_password_hash(user["password"], password):
        return json_error("Invalid email or password", 401)
    token = create_session(user["id"])
    shop = get_shop_for_user(user["id"])
    return jsonify(
        {
            "success": True,
            "token": token,
            "user": serialize_user(user),
            "shop": serialize_shop(shop) if shop else None,
            "hasShop": bool(shop),
        }
    )


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    if token:
        get_db().execute("DELETE FROM sessions WHERE token = ?", (token,))
        get_db().commit()
    return jsonify({"success": True})


@app.route("/api/auth/me", methods=["GET"])
@auth_required
def auth_me():
    shop = get_shop_for_user(g.current_user["id"])
    return jsonify(
        {
            "success": True,
            "user": serialize_user(g.current_user),
            "shop": serialize_shop(shop) if shop else None,
            "hasShop": bool(shop),
        }
    )


@app.route("/api/uploads/image", methods=["POST"])
@auth_required
def upload_image_route():
    file_storage = request.files.get("image")
    if not file_storage or not file_storage.filename:
        return json_error("Image file is required")
    try:
        image_url = save_uploaded_image(file_storage, prefix="vsb")
    except ValueError as exc:
        return json_error(str(exc))
    return jsonify({"success": True, "imageUrl": image_url, "image_url": image_url})


@app.route("/api/auth/update-profile", methods=["PATCH"])
@auth_required
def auth_update_profile():
    payload = request.get_json(silent=True) or {}
    first_name = (payload.get("firstName") or g.current_user["first_name"]).strip()
    last_name = (payload.get("lastName") or g.current_user["last_name"]).strip()
    phone = (payload.get("phone") or g.current_user["phone"]).strip()
    get_db().execute(
        "UPDATE users SET first_name = ?, last_name = ?, phone = ? WHERE id = ?",
        (first_name, last_name, phone, g.current_user["id"]),
    )
    get_db().commit()
    user = get_db().execute("SELECT * FROM users WHERE id = ?", (g.current_user["id"],)).fetchone()
    return jsonify({"success": True, "user": serialize_user(user)})


@app.route("/api/auth/forgot-password", methods=["POST"])
def auth_forgot_password():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    if not email:
        return json_error("Email is required")
    user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not user:
        return json_error("User not found", 404)
    otp = f"{secrets.randbelow(1000000):06d}"
    expires_at = (utc_now() + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    get_db().execute("UPDATE users SET otp_code = ?, otp_expires = ? WHERE id = ?", (otp, expires_at, user["id"]))
    get_db().commit()
    return jsonify({"success": True, "otp": otp})


@app.route("/api/auth/verify-otp", methods=["POST"])
def auth_verify_otp():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    otp = (payload.get("otp") or "").strip()
    user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not user or user["otp_code"] != otp:
        return json_error("Invalid OTP", 400)
    if parse_db_datetime(user["otp_expires"]) < utc_now():
        return json_error("OTP expired", 400)
    token = create_session(user["id"])
    return jsonify({"success": True, "token": token})


@app.route("/api/auth/reset-password", methods=["POST"])
@auth_required
def auth_reset_password():
    payload = request.get_json(silent=True) or {}
    password = (payload.get("password") or "").strip()
    if len(password) < 8:
        return json_error("Password must be at least 8 characters")
    hashed_pwd = generate_password_hash(password)
    get_db().execute(
        "UPDATE users SET password = ?, otp_code = '', otp_expires = '' WHERE id = ?",
        (hashed_pwd, g.current_user["id"]),
    )
    get_db().commit()
    return jsonify({"success": True})


@app.route("/api/shop", methods=["GET"])
@auth_required
def get_shop():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    return jsonify({"success": True, "shop": serialize_shop(shop)})


@app.route("/api/shop", methods=["POST"])
@auth_required
def create_shop_route():
    if get_shop_for_user(g.current_user["id"]):
        return json_error("User already has a shop", 409)
    payload = request.get_json(silent=True) or {}
    shop_name = (payload.get("shopName") or payload.get("name") or "").strip()
    category = (payload.get("category") or "").strip()
    if not shop_name or not category:
        return json_error("Shop name and category are required")
    shop_emoji = (payload.get("shopEmoji") or payload.get("emoji") or "SHOP").strip() or "SHOP"
    tagline = (payload.get("tagline") or "").strip()
    description = (payload.get("description") or "").strip()
    color = (payload.get("color") or "#4f46e5").strip()
    template = (payload.get("template") or "minimal").strip()
    plan = (payload.get("plan") or "starter").strip()
    delivery_types = payload.get("deliveryTypes") or []
    hours = payload.get("hours") or default_hours()
    closed_days = payload.get("closedDays") or default_closed_days()
    logo_url = (payload.get("logoUrl") or payload.get("logo_url") or "").strip()
    banner_url = (payload.get("bannerUrl") or payload.get("banner_url") or "").strip()
    contact_email = (payload.get("contactEmail") or payload.get("contact_email") or g.current_user["email"]).strip()
    contact_phone = (payload.get("contactPhone") or payload.get("contact_phone") or g.current_user["phone"]).strip()
    delivery_fee = safe_float(
        (payload.get("deliverySettings") or {}).get("deliveryFee") if isinstance(payload.get("deliverySettings"), dict) else payload.get("deliveryFee"),
        0,
    )
    subdomain = ensure_unique_subdomain(shop_name)
    shop_id = create_shop(
        get_db(),
        g.current_user["id"],
        shop_name,
        shop_emoji,
        tagline,
        category,
        color,
        subdomain,
        template=template,
        plan=plan,
        delivery_types=delivery_types,
        hours=hours,
        closed_days=closed_days,
        description=description,
        logo_url=logo_url,
        banner_url=banner_url,
        contact_email=contact_email,
        contact_phone=contact_phone,
        delivery_fee=delivery_fee,
    )
    add_notification(get_db(), shop_id, "SHOP", "#ede9fe", "Shop launched", f"{shop_name} is now live", "info")
    get_db().commit()
    shop = get_shop_by_id(shop_id)
    return jsonify({"success": True, "shop": serialize_shop(shop)})


@app.route("/api/shop", methods=["PATCH", "PUT"])
@auth_required
def update_shop_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    payload = request.get_json(silent=True) or {}
    fields = []
    values = []

    if "shopName" in payload or "name" in payload:
        name = (payload.get("shopName") or payload.get("name") or "").strip()
        if name:
            fields.append("name = ?")
            values.append(name)
    if "shopEmoji" in payload or "emoji" in payload:
        fields.append("emoji = ?")
        values.append((payload.get("shopEmoji") or payload.get("emoji") or "SHOP").strip() or "SHOP")
    if "tagline" in payload:
        fields.append("tagline = ?")
        values.append((payload.get("tagline") or "").strip())
    if "description" in payload:
        fields.append("description = ?")
        values.append((payload.get("description") or "").strip())
    if "category" in payload:
        fields.append("category = ?")
        values.append((payload.get("category") or "").strip())
    if "color" in payload:
        fields.append("color = ?")
        values.append((payload.get("color") or "#4f46e5").strip())
    if "logoUrl" in payload or "logo_url" in payload:
        fields.append("logo_url = ?")
        values.append((payload.get("logoUrl") or payload.get("logo_url") or "").strip())
    if "bannerUrl" in payload or "banner_url" in payload:
        fields.append("banner_url = ?")
        values.append((payload.get("bannerUrl") or payload.get("banner_url") or "").strip())
    if "contactEmail" in payload or "contact_email" in payload:
        fields.append("contact_email = ?")
        values.append((payload.get("contactEmail") or payload.get("contact_email") or "").strip())
    if "contactPhone" in payload or "contact_phone" in payload:
        fields.append("contact_phone = ?")
        values.append((payload.get("contactPhone") or payload.get("contact_phone") or "").strip())
    if "template" in payload:
        fields.append("template = ?")
        values.append((payload.get("template") or "minimal").strip())
    if "plan" in payload:
        fields.append("plan = ?")
        values.append((payload.get("plan") or "starter").strip())
    if "deliveryTypes" in payload:
        fields.append("delivery_types = ?")
        values.append(json.dumps(payload.get("deliveryTypes") or []))
    if "hours" in payload:
        fields.append("hours = ?")
        values.append(json.dumps(payload.get("hours") or {}))
    if "closedDays" in payload:
        fields.append("closed_days = ?")
        values.append(json.dumps(payload.get("closedDays") or {}))
    if "status" in payload:
        fields.append("status = ?")
        values.append((payload.get("status") or "live").strip())
    delivery_settings = payload.get("deliverySettings") or {}
    if "zone" in delivery_settings:
        fields.append("delivery_zone = ?")
        values.append(delivery_settings["zone"])
    if "minOrder" in delivery_settings:
        fields.append("min_order = ?")
        values.append(delivery_settings["minOrder"])
    if "prepTime" in delivery_settings:
        fields.append("prep_time = ?")
        values.append(delivery_settings["prepTime"])
    if "maxOrders" in delivery_settings:
        fields.append("max_orders = ?")
        values.append(int(delivery_settings["maxOrders"]))
    if "deliveryFee" in delivery_settings:
        fields.append("delivery_fee = ?")
        values.append(safe_float(delivery_settings["deliveryFee"], 0))

    if not fields:
        return jsonify({"success": True, "shop": serialize_shop(shop)})

    fields.append("updated_at = ?")
    values.append(now_string())
    values.append(shop["id"])
    get_db().execute(f"UPDATE shops SET {', '.join(fields)} WHERE id = ?", values)
    get_db().commit()
    updated = get_shop_by_id(shop["id"])
    return jsonify({"success": True, "shop": serialize_shop(updated)})


@app.route("/api/shop", methods=["DELETE"])
@auth_required
def delete_shop_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    get_db().execute("DELETE FROM shops WHERE id = ?", (shop["id"],))
    get_db().commit()
    return jsonify({"success": True})


@app.route("/api/products", methods=["GET"])
@auth_required
def list_products():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "products": []})
    query = request.args.get("q", "").strip().lower()
    delivery = request.args.get("delivery", "").strip()
    category = request.args.get("category", "").strip().lower()
    active = request.args.get("active", "").strip().lower()
    stock = request.args.get("stock", "").strip().lower()
    min_price = safe_float(request.args.get("min_price"), 0)
    max_price_raw = request.args.get("max_price")
    sql = "SELECT * FROM products WHERE shop_id = ?"
    params = [shop["id"]]
    if query:
        sql += " AND (LOWER(name) LIKE ? OR LOWER(description) LIKE ? OR LOWER(COALESCE(category, '')) LIKE ?)"
        params.extend([f"%{query}%", f"%{query}%", f"%{query}%"])
    if delivery:
        sql += " AND delivery = ?"
        params.append(delivery)
    if category:
        sql += " AND LOWER(COALESCE(category, '')) = ?"
        params.append(category)
    if active in {"live", "paused"}:
        sql += " AND active = ?"
        params.append(1 if active == "live" else 0)
    if stock == "in":
        sql += " AND COALESCE(in_stock, 1) = 1 AND COALESCE(stock_quantity, 0) > 0"
    elif stock == "out":
        sql += " AND (COALESCE(in_stock, 1) = 0 OR COALESCE(stock_quantity, 0) <= 0)"
    if min_price > 0:
        sql += " AND price >= ?"
        params.append(min_price)
    if max_price_raw not in (None, ""):
        max_price = safe_float(max_price_raw, 0)
        if max_price > 0:
            sql += " AND price <= ?"
            params.append(max_price)
    sql += " ORDER BY created_at DESC"
    rows = get_db().execute(sql, params).fetchall()
    return jsonify({"success": True, "products": [serialize_product(row) for row in rows]})


@app.route("/api/products", methods=["POST"])
@auth_required
def create_product_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    if not name:
        return json_error("Product name is required")
    try:
        price = round(float(payload.get("price") or 0), 2)
    except (TypeError, ValueError):
        return json_error("Price must be a number")
    if price <= 0:
        return json_error("Price must be greater than 0")
    stock_source = payload.get("stockQuantity") if "stockQuantity" in payload else payload.get("stock_quantity", 25)
    stock_quantity, in_stock = normalize_stock(stock_source)
    product_id = create_product(
        get_db(),
        shop["id"],
        name,
        price,
        (payload.get("emoji") or "PACKAGE").strip() or "PACKAGE",
        (payload.get("delivery") or "FOOD").strip() or "FOOD",
        (payload.get("description") or "").strip(),
        (payload.get("offer") or "").strip(),
        1,
        (payload.get("imageUrl") or payload.get("image_url") or "").strip(),
        (payload.get("category") or "").strip(),
        stock_quantity,
        in_stock,
    )
    add_notification(get_db(), shop["id"], "PRODUCT", "#dcfce7", "Product added", f"{name} is now live in your catalog", "info")
    get_db().execute("UPDATE shops SET updated_at = ? WHERE id = ?", (now_string(), shop["id"]))
    get_db().commit()
    product = get_db().execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    return jsonify({"success": True, "product": serialize_product(product)}), 201


@app.route("/api/products/<product_id>", methods=["PATCH"])
@auth_required
def update_product_route(product_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    product = get_db().execute(
        "SELECT * FROM products WHERE id = ? AND shop_id = ?",
        (product_id, shop["id"]),
    ).fetchone()
    if not product:
        return json_error("Product not found", 404)
    payload = request.get_json(silent=True) or {}
    fields = []
    values = []
    for key, column in [
        ("name", "name"),
        ("emoji", "emoji"),
        ("delivery", "delivery"),
        ("category", "category"),
        ("description", "description"),
        ("offer", "offer"),
        ("imageUrl", "image_url"),
        ("image_url", "image_url"),
    ]:
        if key in payload:
            fields.append(f"{column} = ?")
            values.append(payload.get(key))
    if "price" in payload:
        try:
            fields.append("price = ?")
            values.append(round(float(payload.get("price")), 2))
        except (TypeError, ValueError):
            return json_error("Price must be a number")
    if "active" in payload:
        fields.append("active = ?")
        values.append(1 if payload.get("active") else 0)
    if "stockQuantity" in payload or "stock_quantity" in payload or "inStock" in payload or "in_stock" in payload:
        source_qty = payload.get("stockQuantity") if "stockQuantity" in payload else payload.get("stock_quantity")
        if source_qty is None and ("inStock" in payload or "in_stock" in payload):
            source_qty = product["stock_quantity"] if (payload.get("inStock") or payload.get("in_stock")) else 0
        qty, stock_flag = normalize_stock(source_qty)
        fields.append("stock_quantity = ?")
        values.append(qty)
        fields.append("in_stock = ?")
        values.append(stock_flag)
    if not fields:
        return jsonify({"success": True, "product": serialize_product(product)})
    fields.append("updated_at = ?")
    values.append(now_string())
    values.append(product_id)
    values.append(shop["id"])
    get_db().execute(f"UPDATE products SET {', '.join(fields)} WHERE id = ? AND shop_id = ?", values)
    get_db().commit()
    updated = get_db().execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    return jsonify({"success": True, "product": serialize_product(updated)})


@app.route("/api/products/<product_id>", methods=["DELETE"])
@auth_required
def delete_product_route(product_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    get_db().execute("DELETE FROM products WHERE id = ? AND shop_id = ?", (product_id, shop["id"]))
    get_db().commit()
    return jsonify({"success": True})


@app.route("/api/products/<shop_id>", methods=["GET"])
def public_products_by_shop(shop_id):
    shop = get_shop_by_id(shop_id)
    if not shop:
        return json_error("Shop not found", 404)
    rows = get_db().execute(
        "SELECT * FROM products WHERE shop_id = ? AND active = 1 ORDER BY created_at DESC",
        (shop_id,),
    ).fetchall()
    return jsonify({"success": True, "shop": serialize_shop(shop), "products": [serialize_product(row) for row in rows]})


@app.route("/api/orders", methods=["GET"])
@auth_required
def list_orders_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "orders": [], "counts": {status: 0 for status in ORDER_STATUSES}})
    filter_status = request.args.get("status", "").strip()
    counts = {status: 0 for status in ORDER_STATUSES}
    for row in get_db().execute(
        "SELECT status, COUNT(*) AS count FROM orders WHERE shop_id = ? GROUP BY status",
        (shop["id"],),
    ).fetchall():
        counts[row["status"]] = int(row["count"])
    sql = "SELECT * FROM orders WHERE shop_id = ?"
    params = [shop["id"]]
    if filter_status:
        sql += " AND status = ?"
        params.append(filter_status)
    sql += " ORDER BY created_at DESC"
    rows = get_db().execute(sql, params).fetchall()
    return jsonify({"success": True, "orders": [serialize_order(row) for row in rows], "counts": counts})


@app.route("/api/orders", methods=["POST"])
@app.route("/api/order", methods=["POST"])
def create_order_route():
    payload = request.get_json(silent=True) or {}
    shop = infer_request_shop(payload)
    if not shop:
        return json_error("Could not determine which shop this order belongs to", 400)

    customer = (payload.get("customer") or payload.get("customer_name") or "").strip()
    if not customer:
        return json_error("Customer name is required")
    delivery = (payload.get("delivery") or "FOOD").strip() or "FOOD"
    phone = (payload.get("phone") or payload.get("customer_phone") or "").strip()
    address = (payload.get("address") or "").strip()
    notes = (payload.get("notes") or "").strip()
    customer_email = (payload.get("customer_email") or "").strip()
    payment_method = (payload.get("payment_method") or "pending").strip() or "pending"
    coupon_code = (payload.get("coupon_code") or payload.get("couponCode") or "").strip().upper()
    delivery_fee = safe_float(shop["delivery_fee"] if "delivery_fee" in shop.keys() else 0, 0)

    items_payload = payload.get("items")
    items_text = ""
    total = payload.get("total") or payload.get("total_amount")
    subtotal = payload.get("subtotal") or total
    items_details = []
    discount_amount = 0.0
    if isinstance(items_payload, list):
        computed_subtotal = 0.0
        for item in items_payload:
            product = None
            product_id = (item.get("product_id") or item.get("id") or "").strip()
            try:
                quantity = int(item.get("quantity") or item.get("qty") or 1)
            except (TypeError, ValueError):
                return json_error("Quantity must be a whole number")
            if quantity < 1:
                return json_error("Quantity must be at least 1")
            if product_id:
                product = get_db().execute(
                    "SELECT * FROM products WHERE id = ? AND shop_id = ?",
                    (product_id, shop["id"]),
                ).fetchone()
            if product:
                if not bool(product["active"]):
                    return json_error(f"{product['name']} is currently unavailable", 409)
                if "stock_quantity" in product.keys():
                    if not int(product["in_stock"] or 0) or safe_int(product["stock_quantity"], 0) < quantity:
                        return json_error(f"{product['name']} is out of stock", 409)
                line_name = product["name"]
                line_total = float(product["price"]) * quantity
                line_image = product["image_url"] if "image_url" in product.keys() else ""
                line_category = product["category"] if "category" in product.keys() else ""
                unit_price = float(product["price"])
            else:
                line_name = item.get("name") or "Item"
                line_total = float(item.get("line_total") or item.get("price") or 0) * quantity
                line_image = item.get("imageUrl") or item.get("image_url") or ""
                line_category = item.get("category") or ""
                unit_price = safe_float(item.get("price"), 0)
            items_details.append(
                {
                    "productId": product_id,
                    "name": line_name,
                    "quantity": quantity,
                    "unitPrice": round(unit_price, 2),
                    "lineTotal": round(line_total, 2),
                    "imageUrl": line_image,
                    "category": line_category,
                }
            )
            computed_subtotal += line_total
        items_text = order_items_to_text(items_details)
        subtotal = round(computed_subtotal, 2)
        if coupon_code:
            code_row = get_discount_code_for_shop(get_db(), shop["id"], coupon_code)
            if not code_row:
                return json_error("Invalid or inactive coupon code", 404)
            discount_amount = compute_discount_amount(subtotal, code_row["discount"])
        total = round(subtotal - discount_amount + delivery_fee, 2)
    else:
        items_text = (items_payload or "").strip()
        try:
            total = round(float(total), 2)
        except (TypeError, ValueError):
            total = 0
        subtotal = round(safe_float(subtotal, total), 2)

    if not items_text or total <= 0:
        return json_error("Order items and total are required")

    if items_details:
        try:
            reserve_inventory_for_items(get_db(), shop["id"], items_details)
        except ValueError as exc:
            return json_error(str(exc), 409)

    order_id = create_order_record(
        get_db(),
        shop["id"],
        customer,
        items_text,
        total,
        delivery,
        phone=phone,
        address=address,
        notes=notes,
        payment_method=payment_method,
        payment_status="pending",
        status="Pending",
        customer_email=customer_email,
        items_json=items_details,
        subtotal=subtotal,
        discount_code=coupon_code,
        discount_amount=discount_amount,
        delivery_fee=delivery_fee,
        inventory_locked=1 if items_details else 0,
    )
    if coupon_code and discount_amount > 0:
        get_db().execute(
            "UPDATE discount_codes SET uses = uses + 1 WHERE shop_id = ? AND UPPER(code) = ?",
            (shop["id"], coupon_code),
        )
    get_db().execute("UPDATE shops SET updated_at = ? WHERE id = ?", (now_string(), shop["id"]))
    get_db().commit()
    row = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return jsonify({"success": True, "order": serialize_order(row)}), 201


@app.route("/api/orders/<order_id>", methods=["GET"])
@auth_required
def get_order_route(order_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    order = get_db().execute(
        "SELECT * FROM orders WHERE id = ? AND shop_id = ?",
        (order_id, shop["id"]),
    ).fetchone()
    if not order:
        return json_error("Order not found", 404)
    return jsonify({"success": True, "order": serialize_order(order)})


@app.route("/api/orders/<order_id>", methods=["PATCH"])
@auth_required
def update_order_route(order_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    order = get_db().execute(
        "SELECT * FROM orders WHERE id = ? AND shop_id = ?",
        (order_id, shop["id"]),
    ).fetchone()
    if not order:
        return json_error("Order not found", 404)
    payload = request.get_json(silent=True) or {}
    status = (payload.get("status") or order["status"]).strip()
    payment_status = (payload.get("paymentStatus") or payload.get("payment_status") or order["payment_status"]).strip()
    became_confirmed = order_is_confirmation_eligible(status) and not order_is_confirmation_eligible(order["status"])
    items_details = load_json(order["items_json"], []) if "items_json" in order.keys() else []
    was_cancelled = order["status"] == "Cancelled"
    will_cancel = status == "Cancelled"
    inventory_locked = int(order["inventory_locked"]) if "inventory_locked" in order.keys() else 1
    if will_cancel and not was_cancelled and inventory_locked and items_details:
        restock_inventory_for_items(get_db(), shop["id"], items_details)
        inventory_locked = 0
    elif was_cancelled and not will_cancel and items_details and not inventory_locked:
        try:
            reserve_inventory_for_items(get_db(), shop["id"], items_details)
        except ValueError as exc:
            return json_error(str(exc), 409)
        inventory_locked = 1
    get_db().execute(
        "UPDATE orders SET status = ?, payment_status = ?, inventory_locked = ?, updated_at = ? WHERE id = ?",
        (status, payment_status, inventory_locked, now_string(), order_id),
    )
    if status == "Delivered":
        add_notification(get_db(), shop["id"], "DONE", "#dcfce7", "Order delivered", f"Order {order_id} marked as delivered", "orders")
    if status == "Cancelled":
        add_notification(get_db(), shop["id"], "WARN", "#fee2e2", "Order cancelled", f"Order {order_id} was cancelled and inventory was updated", "orders")
    if became_confirmed:
        send_order_confirmation_if_needed(get_db(), order_id)
    get_db().commit()
    updated = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return jsonify({"success": True, "order": serialize_order(updated)})


@app.route("/api/orders/<order_id>/confirmation-email", methods=["POST"])
@auth_required
def resend_confirmation_email_route(order_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    order = get_db().execute(
        "SELECT * FROM orders WHERE id = ? AND shop_id = ?",
        (order_id, shop["id"]),
    ).fetchone()
    if not order:
        return json_error("Order not found", 404)

    result = send_order_confirmation_if_needed(get_db(), order_id, force=True)
    if not result["sent"]:
        message = result["reason"]
        status_code = 400
        if message == "SMTP email is not configured":
            status_code = 503
        elif message == "Confirmation email can only be sent after the order is confirmed":
            status_code = 409
        get_db().commit()
        return json_error(message, status_code)

    get_db().commit()
    updated = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return jsonify(
        {
            "success": True,
            "order": serialize_order(updated),
            "message": f"Confirmation email sent to {result['to']}",
            "sentAt": result["sent_at"],
        }
    )


@app.route("/api/customers", methods=["GET"])
@auth_required
def list_customers_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "customers": []})
    query = request.args.get("q", "").strip().lower()
    sql = "SELECT * FROM customers WHERE shop_id = ?"
    params = [shop["id"]]
    if query:
        sql += " AND (LOWER(name) LIKE ? OR LOWER(email) LIKE ?)"
        params.extend([f"%{query}%", f"%{query}%"])
    sql += " ORDER BY total_spent DESC, updated_at DESC"
    rows = get_db().execute(sql, params).fetchall()
    return jsonify({"success": True, "customers": [serialize_customer(row) for row in rows]})


@app.route("/api/offers", methods=["GET"])
@auth_required
def list_offers_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "offers": []})
    rows = get_db().execute(
        "SELECT * FROM offers WHERE shop_id = ? ORDER BY created_at DESC",
        (shop["id"],),
    ).fetchall()
    return jsonify({"success": True, "offers": [serialize_offer(row) for row in rows]})


@app.route("/api/offers", methods=["POST"])
@auth_required
def create_offer_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    value = (payload.get("value") or "").strip()
    if not name or not value:
        return json_error("Offer name and value are required")
    offer_id = str(uuid.uuid4())
    get_db().execute(
        """
        INSERT INTO offers (id, shop_id, name, type, value, product, active, uses, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?, ?)
        """,
        (
            offer_id,
            shop["id"],
            name,
            (payload.get("type") or "percentage").strip(),
            value,
            (payload.get("product") or "All products").strip(),
            now_string(),
            now_string(),
        ),
    )
    add_notification(get_db(), shop["id"], "TAG", "#fef9c3", "Offer created", f"{name} is live on your shop", "info")
    get_db().commit()
    offer = get_db().execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
    return jsonify({"success": True, "offer": serialize_offer(offer)}), 201


@app.route("/api/offers/<offer_id>", methods=["PATCH"])
@auth_required
def update_offer_route(offer_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    offer = get_db().execute(
        "SELECT * FROM offers WHERE id = ? AND shop_id = ?",
        (offer_id, shop["id"]),
    ).fetchone()
    if not offer:
        return json_error("Offer not found", 404)
    payload = request.get_json(silent=True) or {}
    fields = []
    values = []
    for key in ("name", "type", "value", "product"):
        if key in payload:
            fields.append(f"{key} = ?")
            values.append(payload.get(key))
    if "active" in payload:
        fields.append("active = ?")
        values.append(1 if payload.get("active") else 0)
    if not fields:
        return jsonify({"success": True, "offer": serialize_offer(offer)})
    fields.append("updated_at = ?")
    values.append(now_string())
    values.append(offer_id)
    values.append(shop["id"])
    get_db().execute(f"UPDATE offers SET {', '.join(fields)} WHERE id = ? AND shop_id = ?", values)
    get_db().commit()
    updated = get_db().execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
    return jsonify({"success": True, "offer": serialize_offer(updated)})


@app.route("/api/offers/<offer_id>", methods=["DELETE"])
@auth_required
def delete_offer_route(offer_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    get_db().execute("DELETE FROM offers WHERE id = ? AND shop_id = ?", (offer_id, shop["id"]))
    get_db().commit()
    return jsonify({"success": True})


@app.route("/api/discount-codes", methods=["GET"])
@auth_required
def list_discount_codes_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "codes": []})
    rows = get_db().execute(
        "SELECT * FROM discount_codes WHERE shop_id = ? ORDER BY created_at DESC",
        (shop["id"],),
    ).fetchall()
    return jsonify({"success": True, "codes": [serialize_discount_code(row) for row in rows]})


@app.route("/api/discount-codes", methods=["POST"])
@auth_required
def create_discount_code_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    payload = request.get_json(silent=True) or {}
    code = (payload.get("code") or "").strip().upper()
    if not code:
        return json_error("Discount code is required")
    try:
        discount = float(payload.get("discount") or 0)
    except (TypeError, ValueError):
        return json_error("Discount must be numeric")
    get_db().execute(
        """
        INSERT INTO discount_codes (id, shop_id, code, discount, active, uses, created_at)
        VALUES (?, ?, ?, ?, 1, 0, ?)
        """,
        (str(uuid.uuid4()), shop["id"], code, discount, now_string()),
    )
    add_notification(get_db(), shop["id"], "TAG", "#fef9c3", "Discount code saved", f"{code} is ready to share", "info")
    get_db().commit()
    return jsonify({"success": True})


@app.route("/api/discount-codes/apply", methods=["POST"])
def apply_discount_code_route():
    payload = request.get_json(silent=True) or {}
    code = (payload.get("code") or "").strip().upper()
    if not code:
        return json_error("Discount code is required")
    shop = infer_request_shop(payload)
    if not shop:
        return json_error("Shop is required", 400)
    code_row = get_discount_code_for_shop(get_db(), shop["id"], code)
    if not code_row:
        return json_error("Invalid or inactive coupon code", 404)
    subtotal = safe_float(payload.get("subtotal"), 0)
    discount_amount = compute_discount_amount(subtotal, code_row["discount"])
    total = round(max(subtotal - discount_amount + safe_float(shop["delivery_fee"] if "delivery_fee" in shop.keys() else 0, 0), 0), 2)
    return jsonify(
        {
            "success": True,
            "code": code_row["code"],
            "discountPercent": safe_float(code_row["discount"], 0),
            "discountAmount": discount_amount,
            "deliveryFee": safe_float(shop["delivery_fee"] if "delivery_fee" in shop.keys() else 0, 0),
            "total": total,
            "shop": serialize_shop(shop),
        }
    )


@app.route("/api/notifications", methods=["GET"])
@auth_required
def list_notifications_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "notifications": [], "unread": 0})
    category = request.args.get("category", "").strip().lower()
    sql = "SELECT * FROM notifications WHERE shop_id = ?"
    params = [shop["id"]]
    if category:
        sql += " AND LOWER(category) = ?"
        params.append(category)
    sql += " ORDER BY created_at DESC LIMIT 50"
    rows = get_db().execute(sql, params).fetchall()
    unread = get_db().execute(
        "SELECT COUNT(*) AS value FROM notifications WHERE shop_id = ? AND unread = 1",
        (shop["id"],),
    ).fetchone()["value"]
    return jsonify(
        {
            "success": True,
            "notifications": [serialize_notification(row) for row in rows],
            "unread": int(unread or 0),
        }
    )


@app.route("/api/notifications/mark-read", methods=["POST"])
@auth_required
def mark_notifications_read_route():
    shop = get_shop_for_user(g.current_user["id"])
    if shop:
        get_db().execute("UPDATE notifications SET unread = 0 WHERE shop_id = ?", (shop["id"],))
        get_db().commit()
    return jsonify({"success": True})


@app.route("/api/notifications/<notification_id>", methods=["DELETE"])
@auth_required
def delete_notification_route(notification_id):
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return json_error("Shop not found", 404)
    get_db().execute(
        "DELETE FROM notifications WHERE id = ? AND shop_id = ?",
        (notification_id, shop["id"]),
    )
    get_db().commit()
    return jsonify({"success": True})


@app.route("/api/payments/summary", methods=["GET"])
@auth_required
def payments_summary_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "total_online_revenue": 0, "cod_orders": 0, "pending_cod": 0})
    return jsonify({"success": True, **build_payment_summary(shop["id"])})


@app.route("/api/analytics", methods=["GET"])
@auth_required
def analytics_route():
    shop = get_shop_for_user(g.current_user["id"])
    if not shop:
        return jsonify({"success": True, "analytics": {}})
    return jsonify({"success": True, "analytics": build_analytics(shop["id"])})


@app.route("/api/storefront/<subdomain>", methods=["GET"])
def storefront_route(subdomain):
    shop = get_shop_by_subdomain(subdomain)
    if not shop:
        return json_error("Shop not found", 404)
    rows = get_db().execute(
        "SELECT * FROM products WHERE shop_id = ? AND active = 1 ORDER BY created_at DESC",
        (shop["id"],),
    ).fetchall()
    return jsonify({"success": True, "shop": serialize_shop(shop), "products": [serialize_product(row) for row in rows]})


@app.route("/api/marketplace/checkout", methods=["POST"])
def marketplace_checkout_route():
    payload = request.get_json(silent=True) or {}
    market_customer = get_marketplace_customer_from_request()
    items_payload = payload.get("items")
    if not isinstance(items_payload, list) or not items_payload:
        return json_error("At least one cart item is required")

    customer_name = (payload.get("customer_name") or payload.get("customer") or "").strip()
    customer_email = (payload.get("customer_email") or "").strip().lower()
    phone = (payload.get("phone") or "").strip()
    address = (payload.get("address") or "").strip()
    notes = (payload.get("notes") or "").strip()
    coupon_code = (payload.get("coupon_code") or payload.get("couponCode") or "").strip().upper()
    if market_customer:
        customer_name = customer_name or market_customer["name"]
        customer_email = customer_email or market_customer["email"]
        phone = phone or market_customer["phone"]
    if not customer_name or not customer_email or not phone or not address:
        return json_error("Name, email, phone, and address are required")

    db = get_db()
    groups = {}
    cart_snapshot = []
    subtotal = 0.0
    for item in items_payload:
        product_id = (item.get("product_id") or item.get("id") or "").strip()
        if not product_id:
            return json_error("Each cart item must include a product_id")
        try:
            quantity = int(item.get("quantity") or item.get("qty") or 1)
        except (TypeError, ValueError):
            return json_error("Quantity must be a whole number")
        if quantity < 1:
            return json_error("Quantity must be at least 1")

        row = db.execute(
            """
            SELECT
                p.*,
                s.name AS shop_name,
                s.subdomain AS shop_subdomain,
                s.category AS shop_category,
                s.color AS shop_color,
                s.emoji AS shop_emoji,
                s.tagline AS shop_tagline,
                s.description AS shop_description,
                s.logo_url AS shop_logo_url,
                s.banner_url AS shop_banner_url,
                s.contact_phone AS shop_contact_phone,
                s.contact_email AS shop_contact_email,
                s.delivery_fee AS shop_delivery_fee,
                s.rating AS shop_rating
            FROM products p
            JOIN shops s ON s.id = p.shop_id
            WHERE p.id = ? AND p.active = 1 AND COALESCE(p.in_stock, 1) = 1
              AND COALESCE(p.stock_quantity, 0) >= ? AND LOWER(COALESCE(s.status, 'live')) = 'live'
            """,
            (product_id, quantity),
        ).fetchone()
        if not row:
            return json_error("One or more products are no longer available", 404)

        product = serialize_marketplace_product(row)
        line_total = round(float(product["price"]) * quantity, 2)
        subtotal += line_total
        cart_item = {
            "productId": product["id"],
            "name": product["name"],
            "emoji": product["emoji"],
            "price": float(product["price"]),
            "quantity": quantity,
            "lineTotal": line_total,
            "imageUrl": product.get("imageUrl", ""),
            "category": product.get("category", ""),
            "delivery": product["delivery"],
            "deliveryLabel": product["deliveryLabel"],
            "shopId": product["shopId"],
            "shopName": product["shopName"],
            "shopSubdomain": product["shopSubdomain"],
        }
        cart_snapshot.append(cart_item)

        key = f"{product['shopId']}::{product['delivery']}"
        if key not in groups:
            groups[key] = {
                "shopId": product["shopId"],
                "shopName": product["shopName"],
                "shopSubdomain": product["shopSubdomain"],
                "delivery": product["delivery"],
                "deliveryLabel": product["deliveryLabel"],
                "items": [],
                "subtotal": 0.0,
                "deliveryFee": safe_float(product.get("shopDeliveryFee"), 0),
            }
        groups[key]["items"].append(cart_item)
        groups[key]["subtotal"] = round(groups[key]["subtotal"] + line_total, 2)

    if market_customer and (
        customer_name != market_customer["name"] or phone != (market_customer["phone"] or "")
    ):
        db.execute(
            "UPDATE marketplace_customers SET name = ?, phone = ?, updated_at = ? WHERE id = ?",
            (customer_name, phone, now_string(), market_customer["id"]),
        )

    delivery_groups = []
    order_ids = []
    matched_code_shop_ids = set()
    discount_total = 0.0
    sorted_groups = sorted(groups.values(), key=lambda item: (delivery_sort_value(item["delivery"]), item["shopName"]))
    if coupon_code:
        for group in sorted_groups:
            code_row = get_discount_code_for_shop(db, group["shopId"], coupon_code)
            if code_row:
                group_discount = compute_discount_amount(group["subtotal"], code_row["discount"])
                group["discountAmount"] = group_discount
                group["discountCode"] = coupon_code
                discount_total = round(discount_total + group_discount, 2)
                matched_code_shop_ids.add(group["shopId"])
            else:
                group["discountAmount"] = 0.0
                group["discountCode"] = ""
        if not matched_code_shop_ids:
            return json_error("That coupon code does not match any shop in this cart", 404)
    else:
        for group in sorted_groups:
            group["discountAmount"] = 0.0
            group["discountCode"] = ""

    for group in sorted_groups:
        items_text = ", ".join(f"{item['name']} x{item['quantity']}" for item in group["items"])
        try:
            reserve_inventory_for_items(db, group["shopId"], group["items"])
        except ValueError as exc:
            return json_error(str(exc), 409)
        group_total = round(group["subtotal"] - group["discountAmount"] + safe_float(group.get("deliveryFee"), 0), 2)
        order_id = create_order_record(
            db,
            group["shopId"],
            customer_name,
            items_text,
            group_total,
            group["delivery"],
            phone=phone,
            address=address,
            notes=notes,
            payment_method="upi",
            payment_status="pending",
            status="Pending",
            customer_email=customer_email,
            items_json=group["items"],
            subtotal=group["subtotal"],
            discount_code=group["discountCode"],
            discount_amount=group["discountAmount"],
            delivery_fee=group.get("deliveryFee", 0),
            inventory_locked=1,
        )
        order_ids.append(order_id)
        db.execute("UPDATE shops SET updated_at = ? WHERE id = ?", (now_string(), group["shopId"]))
        if group["discountCode"]:
            db.execute(
                "UPDATE discount_codes SET uses = uses + 1 WHERE shop_id = ? AND UPPER(code) = ?",
                (group["shopId"], group["discountCode"]),
            )
        delivery_groups.append(
            {
                "orderId": order_id,
                "shopId": group["shopId"],
                "shopName": group["shopName"],
                "shopSubdomain": group["shopSubdomain"],
                "delivery": group["delivery"],
                "deliveryLabel": group["deliveryLabel"],
                "subtotal": round(group["subtotal"], 2),
                "discountAmount": round(group["discountAmount"], 2),
                "deliveryFee": round(safe_float(group.get("deliveryFee"), 0), 2),
                "total": group_total,
                "items": group["items"],
            }
        )

    checkout_id = "CHK-" + uuid.uuid4().hex[:10].upper()
    timestamp = now_string()
    db.execute(
        """
        INSERT INTO marketplace_checkouts (
            id, customer_id, customer_name, customer_email, phone, address, notes,
            items_json, order_ids, delivery_groups, coupon_code, discount_amount, total, payment_method, payment_status,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'upi', 'pending', ?, ?)
        """,
        (
            checkout_id,
            market_customer["id"] if market_customer else None,
            customer_name,
            customer_email,
            phone,
            address,
            notes,
            json.dumps(cart_snapshot),
            json.dumps(order_ids),
            json.dumps(delivery_groups),
            coupon_code,
            round(discount_total, 2),
            round(subtotal - discount_total + sum(safe_float(group.get("deliveryFee"), 0) for group in sorted_groups), 2),
            timestamp,
            timestamp,
        ),
    )
    db.commit()
    checkout = db.execute("SELECT * FROM marketplace_checkouts WHERE id = ?", (checkout_id,)).fetchone()
    return jsonify({"success": True, "checkout": serialize_marketplace_checkout(checkout)})


@app.route("/api/payment/create-order", methods=["POST"])
@app.route("/api/create-payment-order", methods=["POST"])
def payment_create_order_route():
    payload = request.get_json(silent=True) or {}
    amount = payload.get("amount")
    currency = (payload.get("currency") or "INR").strip().upper()
    receipt = (payload.get("receipt") or payload.get("order_id") or "").strip()
    if amount in (None, "") or not receipt:
        return json_error("Amount and receipt are required")
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return json_error("Amount must be numeric")
    try:
        data = create_mock_or_live_razorpay_order(amount, currency, receipt)
    except ValueError as exc:
        return json_error(str(exc), 502)
    order = get_db().execute("SELECT * FROM orders WHERE id = ?", (receipt,)).fetchone()
    if order:
        get_db().execute(
            "UPDATE orders SET razorpay_order_id = ?, updated_at = ? WHERE id = ?",
            (data["razorpay_order_id"], now_string(), receipt),
        )
        get_db().commit()
    return jsonify(data)


@app.route("/api/marketplace/payment/create-order", methods=["POST"])
def marketplace_payment_create_order_route():
    payload = request.get_json(silent=True) or {}
    checkout_id = (payload.get("checkout_id") or "").strip()
    if not checkout_id:
        return json_error("Checkout ID is required")
    checkout = get_db().execute("SELECT * FROM marketplace_checkouts WHERE id = ?", (checkout_id,)).fetchone()
    if not checkout:
        return json_error("Checkout not found", 404)
    try:
        data = create_mock_or_live_razorpay_order(float(checkout["total"]), "INR", checkout_id)
    except ValueError as exc:
        return json_error(str(exc), 502)
    get_db().execute(
        "UPDATE marketplace_checkouts SET razorpay_order_id = ?, updated_at = ? WHERE id = ?",
        (data["razorpay_order_id"], now_string(), checkout_id),
    )
    for order_id in load_json(checkout["order_ids"], []):
        get_db().execute(
            "UPDATE orders SET razorpay_order_id = ?, updated_at = ? WHERE id = ?",
            (data["razorpay_order_id"], now_string(), order_id),
        )
    get_db().commit()
    updated = get_db().execute("SELECT * FROM marketplace_checkouts WHERE id = ?", (checkout_id,)).fetchone()
    return jsonify({**data, "checkout": serialize_marketplace_checkout(updated), "paymentMethod": "upi"})


@app.route("/api/payment/verify", methods=["POST"])
@app.route("/api/verify-payment", methods=["POST"])
def payment_verify_route():
    payload = request.get_json(silent=True) or {}
    order_id = (payload.get("order_id") or "").strip()
    razorpay_order_id = (payload.get("razorpay_order_id") or "").strip()
    razorpay_payment_id = (payload.get("razorpay_payment_id") or "").strip()
    razorpay_signature = (payload.get("razorpay_signature") or "").strip()
    method = (payload.get("method") or "upi").strip() or "upi"
    if not order_id or not razorpay_payment_id:
        return json_error("Order ID and payment ID are required")
    order = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return json_error("Order not found", 404)
    if RAZORPAY_KEY_SECRET and razorpay_signature and not razorpay_signature.startswith("mock") and razorpay_order_id:
        body = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
        expected = hmac.new(RAZORPAY_KEY_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, razorpay_signature):
            return json_error("Invalid Razorpay signature", 400)
    updated = mark_order_paid(get_db(), order_id, method, razorpay_payment_id, razorpay_order_id, razorpay_signature)
    get_db().commit()
    return jsonify({"success": True, "order": serialize_order(updated)})


@app.route("/api/marketplace/payment/verify", methods=["POST"])
def marketplace_payment_verify_route():
    payload = request.get_json(silent=True) or {}
    checkout_id = (payload.get("checkout_id") or "").strip()
    razorpay_order_id = (payload.get("razorpay_order_id") or "").strip()
    razorpay_payment_id = (payload.get("razorpay_payment_id") or "").strip()
    razorpay_signature = (payload.get("razorpay_signature") or "").strip()
    method = "upi"
    if not checkout_id or not razorpay_payment_id:
        return json_error("Checkout ID and payment ID are required")
    checkout = get_db().execute("SELECT * FROM marketplace_checkouts WHERE id = ?", (checkout_id,)).fetchone()
    if not checkout:
        return json_error("Checkout not found", 404)
    razorpay_order_id = razorpay_order_id or (checkout["razorpay_order_id"] or "")
    if RAZORPAY_KEY_SECRET and razorpay_signature and not razorpay_signature.startswith("mock") and razorpay_order_id:
        body = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
        expected = hmac.new(RAZORPAY_KEY_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, razorpay_signature):
            return json_error("Invalid Razorpay signature", 400)
    get_db().execute(
        """
        UPDATE marketplace_checkouts
        SET payment_method = 'upi', payment_status = 'paid', payment_id = ?, razorpay_order_id = ?,
            razorpay_signature = ?, updated_at = ?
        WHERE id = ?
        """,
        (razorpay_payment_id, razorpay_order_id, razorpay_signature, now_string(), checkout_id),
    )
    updated_orders = []
    for order_id in load_json(checkout["order_ids"], []):
        updated_order = mark_order_paid(get_db(), order_id, method, razorpay_payment_id, razorpay_order_id, razorpay_signature)
        if updated_order:
            updated_orders.append(serialize_order(updated_order))
    get_db().commit()
    updated_checkout = get_db().execute("SELECT * FROM marketplace_checkouts WHERE id = ?", (checkout_id,)).fetchone()
    return jsonify(
        {
            "success": True,
            "checkout": serialize_marketplace_checkout(updated_checkout),
            "orders": updated_orders,
        }
    )


@app.route("/api/payment/cod", methods=["POST"])
def payment_cod_route():
    payload = request.get_json(silent=True) or {}
    order_id = (payload.get("order_id") or "").strip()
    if not order_id:
        return json_error("Order ID is required")
    order = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return json_error("Order not found", 404)
    get_db().execute(
        """
        UPDATE orders
        SET payment_method = 'cod', payment_status = 'cod_pending', status = 'Confirmed', updated_at = ?
        WHERE id = ?
        """,
        (now_string(), order_id),
    )
    add_notification(
        get_db(),
        order["shop_id"],
        "COD",
        "#fef9c3",
        "COD order confirmed",
        f"Order {order_id} will be collected on delivery",
        "orders",
    )
    send_order_confirmation_if_needed(get_db(), order_id)
    get_db().commit()
    updated = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return jsonify({"success": True, "order": serialize_order(updated)})


@app.route("/api/payment/status/<order_id>", methods=["GET"])
def payment_status_route(order_id):
    order = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return json_error("Order not found", 404)
    return jsonify(
        {
            "success": True,
            "order_id": order_id,
            "payment_status": order["payment_status"],
            "payment_method": order["payment_method"],
            "payment_id": order["payment_id"],
            "total": float(order["total"]),
        }
    )


@app.route("/api/order-tracking", methods=["POST"])
def order_tracking_route():
    payload = request.get_json(silent=True) or {}
    order_id = (payload.get("order_id") or payload.get("orderId") or "").strip()
    contact = (payload.get("contact") or payload.get("phone") or payload.get("email") or "").strip().lower()
    if not order_id or not contact:
        return json_error("Order ID and phone/email are required")
    order = get_db().execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return json_error("Order not found", 404)
    phone = (order["phone"] or "").strip().lower()
    email = (order["customer_email"] or "").strip().lower()
    if contact not in {phone, email}:
        return json_error("Order details did not match our records", 403)
    shop = get_shop_by_id(order["shop_id"])
    return jsonify(
        {
            "success": True,
            "order": serialize_order(order),
            "shop": serialize_shop(shop) if shop else None,
            "timeline": [
                {"label": "Order placed", "done": True},
                {"label": "Preparing", "done": order["status"] in {"Preparing", "Confirmed", "Out for delivery", "Delivered"}},
                {"label": "Confirmed", "done": order["status"] in {"Confirmed", "Out for delivery", "Delivered"}},
                {"label": "Out for delivery", "done": order["status"] in {"Out for delivery", "Delivered"}},
                {"label": "Delivered", "done": order["status"] == "Delivered"},
            ],
        }
    )


init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, debug=True)
