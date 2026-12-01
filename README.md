# Farmer Consumer Interaction (FCI) - Real-Time Shop (Python + MySQL)

A Flipkart-style web shop where **farmers sell directly to consumers** - no
middlemen. Built with Flask, Flask-SocketIO (WebSockets) and MySQL.

## Features

| Area | What you get |
|---|---|
| **Storefront** | Search bar with live suggestions, category strip, hero carousel, product cards with "Only N left" / "Sold out" ribbons |
| **Browse** | Filters (category, price range, in-stock) and sorting (newest, price, name) |
| **Product page** | Add to Cart, Buy Now, live stock/price, seller online status, similar products |
| **Cart & checkout** | Quantity +/-, price details, delivery address, **Cash on Delivery** (no payment gateway) |
| **Orders** | Consumer: order tracker (Placed → Packed → Shipped → Delivered), cancel while Placed. Farmer: orders list, status updates |
| **Real time** | New listings appear live; farmer gets new-order alerts; consumer sees status change live; live stock sync; live farmer-consumer chat with typing indicator; online/offline presence; notification bell dropdown |
| **Accounts** | Farmer and consumer registration/login (hashed passwords), farmer product CRUD with image upload, contact form |

## Tech stack
Python 3.9+, Flask, Flask-SocketIO + simple-websocket, PyMySQL, MySQL 8 / MariaDB 10, Jinja2, vanilla JS, CSS (green & white theme).

## Setup

1. Install Python 3.9+ and MySQL (or MariaDB), and make sure the MySQL server is running.
2. Install dependencies (a virtual environment is recommended):
   ```bash
   cd FCI-Python
   pip install -r requirements.txt
   ```
3. Tell the app how to reach MySQL (defaults: `localhost:3306`, user `root`, empty password, database `farmer_consumer`):
   ```bash
   # Linux / macOS
   export FCI_DB_USER=root
   export FCI_DB_PASSWORD=your_mysql_password
   # Windows (cmd)           set FCI_DB_PASSWORD=your_mysql_password
   # Windows (PowerShell)    $env:FCI_DB_PASSWORD="your_mysql_password"
   ```
   Optional: `FCI_DB_HOST`, `FCI_DB_PORT`, `FCI_DB_NAME`.
4. Create the database, tables and sample data:
   ```bash
   python database.py        # WARNING: resets all FCI tables
   ```
5. Run:
   ```bash
   python app.py             # not "flask run" - Socket.IO needs its own runner
   ```
   Open http://localhost:5000

On every start the app also runs a safe schema check that **adds any missing
tables (e.g. cart and orders) without deleting your data**, so upgrading an
existing database just works.

## Try it (two browser windows)

1. Window A - farmer: `ramesh@example.com` / `ramesh123` (or register a new farmer).
2. Window B (private window) - consumer: register, search, **Add to Cart**, **Place Order**.
3. Window A instantly shows a new-order alert. Open **Orders** and set the status to Packed / Shipped.
4. Window B's **My Orders** tracker moves live. Try the chat box on a product page too.
5. In Window A add a product - it appears live on Window B's home/browse page.

## Project structure
```
app.py                 routes + Socket.IO events
database.py            MySQL connection, schema setup, sample data
schema.sql             8 tables with primary/foreign keys (idempotent)
templates/             base, index, view_products, product_details, cart, checkout,
                       orders, farmer_orders, farmer_dashboard, add/edit_product,
                       chat_room, farmer_inbox, login, register, contact, _macros
static/css/            style.css (base) + shop.css (Flipkart-style layout)
static/js/             realtime.js (sockets, cards, bell, add-to-cart), script.js (UI)
static/img/            placeholder.svg      static/images/   uploaded product photos
```
Tables: `farmers, consumers, products, contact_messages, chat_messages, notifications, cart_items, orders`.

## Admin Panel

Open **http://localhost:5000/admin/login**

| Email | Password |
|-------|----------|
| admin@fci.com | admin123 |

**Change the password after first login** (Admin > Account). To set your own defaults before the first run, use the
environment variables `FCI_ADMIN_EMAIL` and `FCI_ADMIN_PASSWORD`.

What the admin can do:

- **Dashboard** - totals, online users, orders in the last 7 days, orders by status, top products, low-stock list, recent orders and messages. Live alerts appear when new users, orders or messages arrive.
- **Farmers / Consumers** - search, block or unblock (a blocked user is signed out instantly and their products are hidden from the shop), delete, and issue a temporary password.
- **Products** - search, filter by category, delete any listing.
- **Orders** - search, filter by status, move an order to any status (cancelling returns the stock). Customer and farmer are notified live.
- **Messages** - read, mark unread, reply by email, delete contact-form messages.
- **Export** - download orders, products, farmers, consumers and messages as CSV.

All admin actions are protected by a CSRF token. Existing databases are upgraded automatically on start (adds `is_active`, `is_read` and the `admins` table) with no data loss.

## Troubleshooting

- **`Can't connect to MySQL server`** - start MySQL and check `FCI_DB_USER` / `FCI_DB_PASSWORD`.
- **`ConnectionError` / HTTP 500 on `/socket.io/...websocket`** - install `simple-websocket`
  (it is in `requirements.txt`) and run with `python app.py`. Debug mode is off by default
  because Flask's debugger reports every closed WebSocket as an error; set `FCI_DEBUG=1`
  only if you need it.
- **Uploads not showing** - check that `static/images/` is writable.

## Notes (project scope)
- Payment is Cash on Delivery only; there is no online payment.
- Presence tracking is in memory - fine for one server process. For several processes use a Redis message queue and a production server (gunicorn + eventlet).
- Set a strong `SECRET_KEY` in `app.py` before any real deployment.
