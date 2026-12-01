"""
database.py
------------
MySQL access layer for FCI, built on PyMySQL (pure Python, no compiler needed).

Configure the connection with environment variables (defaults shown):

    FCI_DB_HOST=localhost
    FCI_DB_PORT=3306
    FCI_DB_USER=root
    FCI_DB_PASSWORD=
    FCI_DB_NAME=farmer_consumer

Example (Linux/macOS):  export FCI_DB_PASSWORD=mysecret
Example (Windows cmd):  set FCI_DB_PASSWORD=mysecret

Run `python database.py` to create the database, tables and sample rows
(this RESETS FCI tables). On every start the app also runs ensure_schema(),
which only adds missing tables and never deletes data.
"""

import os
import pymysql
import pymysql.cursors

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")

DB_HOST = os.environ.get("FCI_DB_HOST", "localhost")
DB_PORT = int(os.environ.get("FCI_DB_PORT", "3306"))
DB_USER = os.environ.get("FCI_DB_USER", "root")
DB_PASSWORD = os.environ.get("FCI_DB_PASSWORD", "MYsql@123")
DB_NAME = os.environ.get("FCI_DB_NAME", "farmer_consumer")

# First admin login (change it from Admin > Account after signing in).
DEFAULT_ADMIN_EMAIL = os.environ.get("FCI_ADMIN_EMAIL", "admin@fci.com")
DEFAULT_ADMIN_PASSWORD = os.environ.get("FCI_ADMIN_PASSWORD", "admin123")


class Connection:
    """
    Thin wrapper over a PyMySQL connection that offers the small interface
    app.py uses:  conn.execute(sql, params) -> cursor,  conn.commit(),
    conn.close().  SQL is written with "?" placeholders and translated to
    PyMySQL's "%s" here. Rows come back as dicts (row["name"]).
    """

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql, params=()):
        cur = self._raw.cursor()
        cur.execute(sql.replace("?", "%s"), params)
        return cur

    def commit(self):
        self._raw.commit()

    def close(self):
        self._raw.close()


def _connect(database=DB_NAME):
    kwargs = {}
    if os.environ.get("FCI_DB_SSL") == "1":   # cloud MySQL (TiDB, Aiven, PlanetScale...) needs TLS
        kwargs["ssl"] = {"ca": os.environ.get("FCI_DB_SSL_CA") or None} if os.environ.get("FCI_DB_SSL_CA") else {"check_hostname": True}
    return pymysql.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=database, charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor, autocommit=False, **kwargs,
    )


def get_connection():
    """Returns a new connection to the farmer_consumer database."""
    return Connection(_connect())


def database_ready():
    """True if the database and the farmers table exist (i.e. first-run setup was done)."""
    try:
        conn = get_connection()
        conn.execute("SELECT 1 FROM farmers LIMIT 1")
        conn.close()
        return True
    except pymysql.MySQLError:
        return False


ALL_TABLES = ["admins", "orders", "cart_items", "notifications", "chat_messages",
              "contact_messages", "products", "consumers", "farmers"]


def ensure_schema(reset=False):
    """
    Creates the database and any missing tables from schema.sql.
    Idempotent: existing tables and data are kept unless reset=True, which
    drops every FCI table first.
    """
    try:
        server = _connect(database=None)  # the database may not exist yet
        cur = server.cursor()
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        cur.execute(f"USE `{DB_NAME}`")
    except pymysql.MySQLError:
        # hosted databases often forbid CREATE DATABASE; connect straight to the existing one
        server = _connect()
        cur = server.cursor()
    if reset:
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in ALL_TABLES:
            cur.execute(f"DROP TABLE IF EXISTS {table}")
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")

    with open(SCHEMA_PATH, "r") as f:
        statements = [s.strip() for s in f.read().split(";") if s.strip()]
    for stmt in statements:
        body = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        # the database itself is handled above (so FCI_DB_NAME is honoured)
        if body and not body.upper().startswith(("CREATE DATABASE", "USE ")):
            cur.execute(body)
    # Upgrade older databases in place (CREATE TABLE IF NOT EXISTS won't add columns).
    for table, column, ddl in [
        ("farmers", "is_active", "TINYINT(1) NOT NULL DEFAULT 1"),
        ("consumers", "is_active", "TINYINT(1) NOT NULL DEFAULT 1"),
        ("contact_messages", "is_read", "TINYINT(1) NOT NULL DEFAULT 0"),
    ]:
        cur.execute(
            "SELECT COUNT(*) AS c FROM information_schema.columns "
            "WHERE table_schema=%s AND table_name=%s AND column_name=%s", (DB_NAME, table, column))
        if cur.fetchone()["c"] == 0:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    server.commit()
    server.close()


def ensure_admin():
    """Creates the default administrator if no admin exists yet."""
    from werkzeug.security import generate_password_hash
    conn = get_connection()
    if conn.execute("SELECT COUNT(*) AS c FROM admins").fetchone()["c"] == 0:
        conn.execute(
            "INSERT INTO admins (name, email, password_hash) VALUES (?, ?, ?)",
            ("Administrator", DEFAULT_ADMIN_EMAIL, generate_password_hash(DEFAULT_ADMIN_PASSWORD)),
        )
        conn.commit()
    conn.close()


def init_db(seed=True):
    """Resets all FCI tables, then optionally inserts sample data."""
    ensure_schema(reset=True)
    if seed:
        _seed_sample_data()
    ensure_admin()


def _seed_sample_data():
    from werkzeug.security import generate_password_hash

    conn = get_connection()
    cur = conn.execute(
        "INSERT INTO farmers (name, mobile, email, address, password_hash) VALUES (?, ?, ?, ?, ?)",
        ("Ramesh Kumar", "9876543210", "ramesh@example.com", "Nalgonda, Telangana",
         generate_password_hash("ramesh123")),
    )
    farmer_id = cur.lastrowid

    conn.execute(
        "INSERT INTO consumers (name, mobile, email, address, password_hash) VALUES (?, ?, ?, ?, ?)",
        ("Anita Sharma", "9123456780", "anita@example.com", "Hyderabad, Telangana",
         generate_password_hash("anita123")),
    )

    for name, cat, price, qty, desc in [
        ("Fresh Tomatoes", "Vegetables", 25.00, 100, "Farm fresh, pesticide-free tomatoes harvested this week."),
        ("Basmati Rice", "Grains", 80.00, 50, "Premium quality basmati rice, 1kg pack."),
    ]:
        conn.execute(
            """INSERT INTO products (farmer_id, product_name, category, price, quantity, description, image_path)
               VALUES (?, ?, ?, ?, ?, ?, NULL)""",
            (farmer_id, name, cat, price, qty, desc),
        )

    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db(seed=True)
    print(f"MySQL database '{DB_NAME}' initialized on {DB_HOST}:{DB_PORT}")