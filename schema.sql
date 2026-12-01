-- ============================================================
-- Farmer Consumer Interaction (FCI) - MySQL schema (real-time edition)
-- Idempotent: safe to run repeatedly (existing data is kept).
-- Run automatically by the app / `python database.py`, or manually:
--   mysql -u root -p < schema.sql
-- ============================================================

CREATE DATABASE IF NOT EXISTS farmer_consumer
    CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE farmer_consumer;


CREATE TABLE IF NOT EXISTS farmers (
    farmer_id     INT AUTO_INCREMENT PRIMARY KEY,
    name          VARCHAR(100) NOT NULL,
    mobile        VARCHAR(15)  NOT NULL,
    email         VARCHAR(100) NOT NULL UNIQUE,
    address       VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    is_online     TINYINT(1) NOT NULL DEFAULT 0,
    is_active     TINYINT(1) NOT NULL DEFAULT 1,
    last_seen     TIMESTAMP NULL DEFAULT NULL,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS consumers (
    consumer_id   INT AUTO_INCREMENT PRIMARY KEY,
    name          VARCHAR(100) NOT NULL,
    mobile        VARCHAR(15)  NOT NULL,
    email         VARCHAR(100) NOT NULL UNIQUE,
    address       VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    is_online     TINYINT(1) NOT NULL DEFAULT 0,
    is_active     TINYINT(1) NOT NULL DEFAULT 1,
    last_seen     TIMESTAMP NULL DEFAULT NULL,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS products (
    product_id    INT AUTO_INCREMENT PRIMARY KEY,
    farmer_id     INT NOT NULL,
    product_name  VARCHAR(100) NOT NULL,
    category      VARCHAR(50)  NOT NULL,
    price         DECIMAL(10,2) NOT NULL,
    quantity      INT NOT NULL,
    description   TEXT,
    image_path    VARCHAR(255),
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_products_farmer
        FOREIGN KEY (farmer_id) REFERENCES farmers(farmer_id) ON DELETE CASCADE,
    INDEX idx_products_farmer (farmer_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS contact_messages (
    message_id    INT AUTO_INCREMENT PRIMARY KEY,
    name          VARCHAR(100) NOT NULL,
    email         VARCHAR(100) NOT NULL,
    message       TEXT NOT NULL,
    is_read       TINYINT(1) NOT NULL DEFAULT 0,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- Real-time chat between a consumer and a farmer about one product.
-- room_id groups a conversation: "p<product_id>_f<farmer_id>_c<consumer_id>"
CREATE TABLE IF NOT EXISTS chat_messages (
    chat_id       INT AUTO_INCREMENT PRIMARY KEY,
    room_id       VARCHAR(60) NOT NULL,
    product_id    INT NOT NULL,
    farmer_id     INT NOT NULL,
    consumer_id   INT NOT NULL,
    sender_role   ENUM('farmer', 'consumer') NOT NULL,
    message       TEXT NOT NULL,
    is_read       TINYINT(1) NOT NULL DEFAULT 0,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_chat_product  FOREIGN KEY (product_id)  REFERENCES products(product_id)   ON DELETE CASCADE,
    CONSTRAINT fk_chat_farmer   FOREIGN KEY (farmer_id)   REFERENCES farmers(farmer_id)     ON DELETE CASCADE,
    CONSTRAINT fk_chat_consumer FOREIGN KEY (consumer_id) REFERENCES consumers(consumer_id) ON DELETE CASCADE,
    INDEX idx_chat_room (room_id)
) ENGINE=InnoDB;

-- Notification feed (new chat message, etc.) for a farmer or consumer.
CREATE TABLE IF NOT EXISTS notifications (
    notification_id INT AUTO_INCREMENT PRIMARY KEY,
    recipient_role  ENUM('farmer', 'consumer') NOT NULL,
    recipient_id    INT NOT NULL,
    title           VARCHAR(200) NOT NULL,
    body            TEXT,
    link            VARCHAR(255),
    is_read         TINYINT(1) NOT NULL DEFAULT 0,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_notif_recipient (recipient_role, recipient_id)
) ENGINE=InnoDB;

-- Shopping cart: one row per (consumer, product).
CREATE TABLE IF NOT EXISTS cart_items (
    cart_item_id  INT AUTO_INCREMENT PRIMARY KEY,
    consumer_id   INT NOT NULL,
    product_id    INT NOT NULL,
    quantity      INT NOT NULL DEFAULT 1,
    added_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_cart_consumer FOREIGN KEY (consumer_id) REFERENCES consumers(consumer_id) ON DELETE CASCADE,
    CONSTRAINT fk_cart_product  FOREIGN KEY (product_id)  REFERENCES products(product_id)   ON DELETE CASCADE,
    UNIQUE KEY uq_cart_consumer_product (consumer_id, product_id)
) ENGINE=InnoDB;

-- Orders: one row per product line. Product name/price/image are copied at
-- order time so history survives if the farmer later edits/deletes the product.
-- Payment is Cash on Delivery (no payment gateway).
CREATE TABLE IF NOT EXISTS orders (
    order_id         INT AUTO_INCREMENT PRIMARY KEY,
    order_ref        VARCHAR(20) NOT NULL,
    consumer_id      INT NOT NULL,
    farmer_id        INT NOT NULL,
    product_id       INT NULL,
    product_name     VARCHAR(100) NOT NULL,
    image_path       VARCHAR(255),
    unit_price       DECIMAL(10,2) NOT NULL,
    quantity         INT NOT NULL,
    total            DECIMAL(10,2) NOT NULL,
    delivery_address VARCHAR(255) NOT NULL,
    contact_mobile   VARCHAR(15) NOT NULL,
    status           ENUM('Placed','Packed','Shipped','Delivered','Cancelled') NOT NULL DEFAULT 'Placed',
    created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_orders_consumer FOREIGN KEY (consumer_id) REFERENCES consumers(consumer_id) ON DELETE CASCADE,
    CONSTRAINT fk_orders_farmer   FOREIGN KEY (farmer_id)   REFERENCES farmers(farmer_id)     ON DELETE CASCADE,
    CONSTRAINT fk_orders_product  FOREIGN KEY (product_id)  REFERENCES products(product_id)   ON DELETE SET NULL,
    INDEX idx_orders_consumer (consumer_id),
    INDEX idx_orders_farmer (farmer_id)
) ENGINE=InnoDB;

-- Administrators (the admin panel). A default admin is created on first start.
CREATE TABLE IF NOT EXISTS admins (
    admin_id      INT AUTO_INCREMENT PRIMARY KEY,
    name          VARCHAR(100) NOT NULL,
    email         VARCHAR(100) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;
