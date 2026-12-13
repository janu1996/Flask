
from database.connection import DatabaseConnection
from hmac import compare_digest
from decimal import Decimal, InvalidOperation
from mysql.connector import IntegrityError, errorcode


# ==============================================
# AUTHENTICATION QUERIES
# ==============================================

class AuthQueries:

    # INSERT USER
    @staticmethod
    def insertUserRecord(name, email, phone, password_hash):

        with DatabaseConnection() as connection:
            with connection.cursor() as cursor:

                cursor.execute(
                    """
                    INSERT INTO USERS (
                        USERNAME,
                        EMAIL,
                        PHONE,
                        HASHPASSWORD,
                        ROLE,
                        IS_VERIFIED
                    )
                    VALUES (%s, %s, %s, %s, 'USER', FALSE)
                    """,
                    (name, email, phone, password_hash)
                )

                user_id = cursor.lastrowid

            connection.commit()
            return user_id

    # GET USER DATA
    @staticmethod
    def getUserData(email):

        with DatabaseConnection() as connection:
            with connection.cursor(
                dictionary=True,
                buffered=True
            ) as cursor:

                cursor.execute(
                    """
                    SELECT
                        USERID AS userid,
                        USERNAME AS username,
                        EMAIL AS email,
                        HASHPASSWORD AS hashpassword,
                        ROLE AS role,
                        IS_ACTIVE AS is_active,
                        IS_VERIFIED AS is_verified
                    FROM USERS
                    WHERE EMAIL = %s
                    """,
                    (email,)
                )

                return cursor.fetchone()

    # SAVE REGISTRATION OTP
    @staticmethod
    def saveVerificationCode(user_id, code_hash):

        with DatabaseConnection() as connection:
            with connection.cursor() as cursor:

                cursor.execute(
                    """
                    UPDATE USERS
                    SET OTP_HASH = %s,
                        OTP_EXPIRES_AT =
                            UTC_TIMESTAMP() + INTERVAL 10 MINUTE,
                        OTP_ATTEMPTS = 0
                    WHERE USERID = %s
                    AND ROLE = 'USER'
                    AND IS_ACTIVE = TRUE
                    AND IS_VERIFIED = FALSE
                    AND (
                        OTP_EXPIRES_AT IS NULL
                        OR OTP_EXPIRES_AT <=
                            UTC_TIMESTAMP() + INTERVAL 9 MINUTE
                    )
                    """,
                    (code_hash, user_id)
                )

                saved = cursor.rowcount == 1

            connection.commit()
            return saved

    # VERIFY REGISTRATION OTP
    @staticmethod
    def verifyCode(user_id, code_hash):

        with DatabaseConnection() as connection:
            with connection.cursor(
                dictionary=True
            ) as cursor:

                cursor.execute(
                    """
                    SELECT OTP_HASH AS otp_hash
                    FROM USERS
                    WHERE USERID = %s
                    AND ROLE = 'USER'
                    AND IS_ACTIVE = TRUE
                    AND IS_VERIFIED = FALSE
                    AND OTP_EXPIRES_AT > UTC_TIMESTAMP()
                    AND OTP_ATTEMPTS < 5
                    FOR UPDATE
                    """,
                    (user_id,)
                )

                pending_user = cursor.fetchone()

                if pending_user is None:
                    return False

                stored_hash = pending_user["otp_hash"]

                verified = (
                    stored_hash is not None
                    and compare_digest(stored_hash, code_hash)
                )

                if verified:

                    cursor.execute(
                        """
                        UPDATE USERS
                        SET IS_VERIFIED = TRUE,
                            OTP_HASH = NULL,
                            OTP_EXPIRES_AT = NULL,
                            OTP_ATTEMPTS = 0
                        WHERE USERID = %s
                        """,
                        (user_id,)
                    )

                else:

                    cursor.execute(
                        """
                        UPDATE USERS
                        SET OTP_ATTEMPTS = OTP_ATTEMPTS + 1
                        WHERE USERID = %s
                        """,
                        (user_id,)
                    )

            connection.commit()
            return verified

    # SAVE PASSWORD RESET OTP
    @staticmethod
    def savePasswordResetCode(user_id, code_hash):

        with DatabaseConnection() as connection:
            with connection.cursor() as cursor:

                cursor.execute(
                    """
                    UPDATE USERS
                    SET RESET_OTP_HASH = %s,
                        RESET_OTP_EXPIRES_AT =
                            UTC_TIMESTAMP() + INTERVAL 10 MINUTE,
                        RESET_OTP_ATTEMPTS = 0
                    WHERE USERID = %s
                    AND ROLE = 'USER'
                    AND IS_ACTIVE = TRUE
                    AND IS_VERIFIED = TRUE
                    AND (
                        RESET_OTP_EXPIRES_AT IS NULL
                        OR RESET_OTP_EXPIRES_AT <=
                            UTC_TIMESTAMP() + INTERVAL 9 MINUTE
                    )
                    """,
                    (code_hash, user_id)
                )

                saved = cursor.rowcount == 1

            connection.commit()
            return saved

    # RESET PASSWORD
    @staticmethod
    def resetPassword(user_id, code_hash, new_password_hash):

        with DatabaseConnection() as connection:
            with connection.cursor(
                dictionary=True
            ) as cursor:

                cursor.execute(
                    """
                    SELECT RESET_OTP_HASH AS otp_hash
                    FROM USERS
                    WHERE USERID = %s
                    AND ROLE = 'USER'
                    AND IS_ACTIVE = TRUE
                    AND IS_VERIFIED = TRUE
                    AND RESET_OTP_EXPIRES_AT > UTC_TIMESTAMP()
                    AND RESET_OTP_ATTEMPTS < 5
                    FOR UPDATE
                    """,
                    (user_id,)
                )

                user = cursor.fetchone()

                if not user:
                    return "expired"

                stored_hash = user["otp_hash"]

                if (
                    stored_hash is None
                    or not compare_digest(stored_hash, code_hash)
                ):

                    cursor.execute(
                        """
                        UPDATE USERS
                        SET RESET_OTP_ATTEMPTS =
                            RESET_OTP_ATTEMPTS + 1
                        WHERE USERID = %s
                        """,
                        (user_id,)
                    )

                    connection.commit()
                    return "invalid"

                cursor.execute(
                    """
                    UPDATE USERS
                    SET HASHPASSWORD = %s,
                        RESET_OTP_HASH = NULL,
                        RESET_OTP_EXPIRES_AT = NULL,
                        RESET_OTP_ATTEMPTS = 0
                    WHERE USERID = %s
                    """,
                    (new_password_hash, user_id)
                )

            connection.commit()
            return "success"


# ==============================================
# FETCH ACTIVE PRODUCTS
# ==============================================

def get_active_products(category="", search=""):

    query = """
        SELECT
            PRODUCTID AS id,
            PRODUCTNAME AS name,
            DESCRIPTION AS description,
            CATEGORY AS category,
            SALEPRICE AS price,
            COALESCE(QUANTITY, 0) AS quantity,
            IMGNAME AS image_name,
            STOREDPATH AS image_path
        FROM PRODUCTS
        WHERE IS_ACTIVE = TRUE
    """

    params = []

    if category:
        query += """
            AND LOWER(TRIM(CATEGORY)) = LOWER(%s)
        """
        params.append(category.strip())

    if search:
        query += """
            AND (
                LOWER(PRODUCTNAME) LIKE %s
                OR LOWER(CATEGORY) LIKE %s
                OR LOWER(DESCRIPTION) LIKE %s
            )
        """

        search_value = f"%{search.strip().lower()}%"

        params.extend([
            search_value,
            search_value,
            search_value
        ])

    query += " ORDER BY PRODUCTID DESC"

    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:

            cursor.execute(query, tuple(params))
            return cursor.fetchall()


# ==============================================
# FETCH SINGLE PRODUCT
# ==============================================

def get_product_by_id(product_id):

    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:

            cursor.execute(
                """
                SELECT
                    PRODUCTID AS id,
                    PRODUCTNAME AS name,
                    DESCRIPTION AS description,
                    CATEGORY AS category,
                    SALEPRICE AS price,
                    COALESCE(QUANTITY, 0) AS quantity,
                    IMGNAME AS image_name,
                    STOREDPATH AS image_path
                FROM PRODUCTS
                WHERE PRODUCTID = %s
                AND IS_ACTIVE = TRUE
                LIMIT 1
                """,
                (product_id,)
            )

            return cursor.fetchone()


# ==============================================
# FETCH PRODUCT CATEGORIES
# ==============================================

def get_product_categories():

    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:

            cursor.execute(
                """
                SELECT DISTINCT TRIM(CATEGORY) AS category
                FROM PRODUCTS
                WHERE IS_ACTIVE = TRUE
                AND CATEGORY IS NOT NULL
                AND TRIM(CATEGORY) <> ''
                ORDER BY category
                """
            )

            return cursor.fetchall()


# ==============================================
# CREATE PENDING ORDER
# ==============================================

def create_pending_order(user_id, cart, checkout_key):
    """
    Creates a pending order and inserts cart products
    into ORDER_DETAILS.

    Duplicate checkout keys are handled safely.
    Stock is validated but not deducted here.
    """

    if not cart:
        raise ValueError("Your cart is empty.")

    if (
        not isinstance(checkout_key, str)
        or len(checkout_key) != 64
    ):
        raise ValueError("Invalid checkout key.")

    with DatabaseConnection() as connection:

        connection.start_transaction()

        try:
            with connection.cursor(
                dictionary=True,
                buffered=True
            ) as cursor:

                # INSERT PENDING ORDER
                try:

                    cursor.execute(
                        """
                        INSERT INTO ORDERS (
                            USERID,
                            STATUS,
                            CHECKOUT_KEY
                        )
                        VALUES (%s, 'PENDING', %s)
                        """,
                        (user_id, checkout_key)
                    )

                except IntegrityError as error:

                    if error.errno != errorcode.ER_DUP_ENTRY:
                        raise

                    connection.rollback()

                    cursor.execute(
                        """
                        SELECT ORDERID
                        FROM ORDERS
                        WHERE CHECKOUT_KEY = %s
                        AND USERID = %s
                        """,
                        (checkout_key, user_id)
                    )

                    existing_order = cursor.fetchone()

                    if existing_order is None:
                        raise

                    return existing_order["ORDERID"]

                order_id = cursor.lastrowid

                # PROCESS CART PRODUCTS
                for product_key, quantity in cart.items():

                    try:
                        product_id = int(product_key)
                        quantity = int(quantity)

                    except (TypeError, ValueError):
                        raise ValueError(
                            "Invalid product or quantity in cart."
                        )

                    if quantity <= 0:
                        raise ValueError(
                            "Product quantity must be greater than zero."
                        )

                    # FETCH PRODUCT AND LOCK STOCK ROW
                    cursor.execute(
                        """
                        SELECT
                            PRODUCTNAME,
                            SALEPRICE,
                            QUANTITY
                        FROM PRODUCTS
                        WHERE PRODUCTID = %s
                        AND IS_ACTIVE = TRUE
                        FOR UPDATE
                        """,
                        (product_id,)
                    )

                    product = cursor.fetchone()

                    if (
                        product is None
                        or product["SALEPRICE"] is None
                    ):
                        raise ValueError(
                            "A product in your cart is unavailable."
                        )

                    available_stock = product["QUANTITY"] or 0

                    # CHECK AVAILABLE STOCK
                    if quantity > available_stock:

                        raise ValueError(
                            f"Check the available stock for "
                            f"{product['PRODUCTNAME']}."
                        )

                    # VALIDATE PRODUCT PRICE
                    try:
                        price = Decimal(
                            str(product["SALEPRICE"])
                        ).quantize(Decimal("0.01"))

                    except (InvalidOperation, TypeError, ValueError):
                        raise ValueError(
                            f"Invalid price for {product['PRODUCTNAME']}."
                        )

                    if price <= 0:

                        raise ValueError(
                            f"Check the price for "
                            f"{product['PRODUCTNAME']}."
                        )

                    # INSERT ORDER DETAILS
                    cursor.execute(
                        """
                        INSERT INTO ORDER_DETAILS (
                            ORDERID,
                            PRODUCTID,
                            QUANTITY,
                            PRICE
                        )
                        VALUES (%s, %s, %s, %s)
                        """,
                        (
                            order_id,
                            product_id,
                            quantity,
                            price
                        )
                    )

            # COMMIT TRANSACTION
            connection.commit()

            return order_id

        except Exception:

            connection.rollback()
            raise


# ==============================================
# GET CUSTOMER ORDER - SINGLE ORDER
# ==============================================

def get_customer_order(order_id, user_id):

    with DatabaseConnection() as connection:

        with connection.cursor(
            dictionary=True,
            buffered=True
        ) as cursor:

            cursor.execute(
                """
                SELECT
                    o.ORDERID AS id,
                    o.STATUS AS status,
                    o.RAZORPAY_ORDER_ID AS razorpay_order_id,
                    o.RAZORPAY_PAYMENT_ID AS payment_id,

                    COALESCE(
                        o.PAYMENT_AMOUNT_PAISE / 100,
                        SUM(d.SUBTOTAL),
                        0
                    ) AS total,

                    o.CREATED_AT AS created_at

                FROM ORDERS AS o

                LEFT JOIN ORDER_DETAILS AS d
                    ON d.ORDERID = o.ORDERID

                WHERE o.ORDERID = %s
                  AND o.USERID = %s

                GROUP BY
                    o.ORDERID,
                    o.STATUS,
                    o.RAZORPAY_ORDER_ID,
                    o.RAZORPAY_PAYMENT_ID,
                    o.PAYMENT_AMOUNT_PAISE,
                    o.CREATED_AT
                """,
                (order_id, user_id)
            )

            return cursor.fetchone()


# ==============================================
# GET CUSTOMER ORDERS - ORDER HISTORY
# ==============================================


def get_customer_orders(user_id):

    with DatabaseConnection() as connection:
        with connection.cursor(
            dictionary=True,
            buffered=True
        ) as cursor:

            cursor.execute(
                """
                SELECT
                    o.ORDERID AS id,
                    o.STATUS AS status,
                    o.CREATED_AT AS created_at,
                    o.RAZORPAY_PAYMENT_ID AS payment_id,

                    COALESCE(
                        o.PAYMENT_AMOUNT_PAISE / 100,
                        SUM(d.SUBTOTAL),
                        0
                    ) AS total,

                    COALESCE(
                        SUM(d.QUANTITY),
                        0
                    ) AS item_count

                FROM ORDERS AS o

                LEFT JOIN ORDER_DETAILS AS d
                    ON d.ORDERID = o.ORDERID

                WHERE o.USERID = %s
                  AND COALESCE(o.HISTORY_HIDDEN, FALSE) = FALSE

                GROUP BY
                    o.ORDERID,
                    o.STATUS,
                    o.CREATED_AT,
                    o.RAZORPAY_PAYMENT_ID,
                    o.PAYMENT_AMOUNT_PAISE

                ORDER BY o.ORDERID DESC
                """,
                (user_id,)
            )

            return cursor.fetchall()



# ==============================================
# GET ORDER INVOICE ITEMS
# ==============================================

def get_order_invoice_items(order_id, user_id):

    with DatabaseConnection() as connection:

        with connection.cursor(
            dictionary=True,
            buffered=True
        ) as cursor:

            cursor.execute(
                """
                SELECT
                    p.PRODUCTNAME AS name,
                    d.QUANTITY AS quantity,
                    d.PRICE AS price,
                    d.SUBTOTAL AS subtotal

                FROM ORDER_DETAILS AS d

                JOIN PRODUCTS AS p
                    ON p.PRODUCTID = d.PRODUCTID

                JOIN ORDERS AS o
                    ON o.ORDERID = d.ORDERID

                WHERE o.ORDERID = %s
                  AND o.USERID = %s
                  AND o.RAZORPAY_PAYMENT_ID IS NOT NULL
                """,
                (order_id, user_id)
            )

            return cursor.fetchall()


# ==============================================
# GET ORDER ITEMS FOR REORDER
# ==============================================

def get_order_items_for_reorder(order_id, user_id):
    """Return product IDs and quantities from a visible customer order."""
    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True, buffered=True) as cursor:
            cursor.execute(
                """
                SELECT
                    d.PRODUCTID AS product_id,
                    SUM(d.QUANTITY) AS quantity
                FROM ORDER_DETAILS AS d
                JOIN ORDERS AS o ON o.ORDERID = d.ORDERID
                WHERE o.ORDERID = %s
                  AND o.USERID = %s
                  AND o.HISTORY_HIDDEN = FALSE
                GROUP BY d.PRODUCTID
                """,
                (order_id, user_id)
            )
            return cursor.fetchall()


# ==============================================
# HIDE ORDER FROM CUSTOMER HISTORY
# ==============================================

def hide_customer_order(order_id, user_id):
    """Hide an order from this customer's history without deleting it."""
    with DatabaseConnection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE ORDERS
                SET HISTORY_HIDDEN = TRUE
                WHERE ORDERID = %s
                  AND USERID = %s
                  AND HISTORY_HIDDEN = FALSE
                """,
                (order_id, user_id)
            )
            hidden = cursor.rowcount == 1
        connection.commit()
        return hidden