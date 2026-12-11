
"""
NEXORA - Razorpay Payment Integration

Features:
1. Create Razorpay orders.
2. Reuse existing Razorpay orders on retry.
3. Recover captured payments.
4. Verify Razorpay payment signatures on server.
5. Verify payment amount, currency and status.
6. Capture authorized payments.
7. Save successful payments in PAYMENTS table.
8. Prevent duplicate payment records.
"""

import os
import hmac
import hashlib
import secrets
import requests

from decimal import Decimal, ROUND_HALF_UP

from flask import (
    Blueprint,
    request,
    session,
    abort,
    current_app,
    jsonify
)

from werkzeug.exceptions import HTTPException
from mysql.connector import Error

from database.connection import DatabaseConnection


# ==============================================
# BLUEPRINT CONFIGURATION
# ==============================================

checkout = Blueprint("checkout", __name__)

RAZORPAY_API = "https://api.razorpay.com/v1"


# ==============================================
# ERROR HANDLERS
# ==============================================

@checkout.errorhandler(HTTPException)
def checkout_error(error):

    return jsonify({
        "success": False,
        "error": error.description
    }), error.code


@checkout.errorhandler(requests.RequestException)
def razorpay_unavailable(error):

    current_app.logger.warning(
        "Razorpay request failed: %s",
        type(error).__name__
    )

    return jsonify({
        "success": False,
        "error": "Razorpay is temporarily unavailable. Please try again."
    }), 502


@checkout.errorhandler(Error)
def database_error(error):

    current_app.logger.exception(
        "Payment database operation failed."
    )

    return jsonify({
        "success": False,
        "error": "Unable to process payment. Please try again."
    }), 500


# ==============================================
# RAZORPAY KEYS
# ==============================================

def razorpay_keys():

    key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()

    key_secret = os.getenv(
        "RAZORPAY_KEY_SECRET", ""
    ).strip()

    if (
        not key_id.startswith("rzp_test_")
        or not key_secret
    ):
        abort(
            503,
            description="Configure valid Razorpay Test Mode keys."
        )

    return key_id, key_secret


# ==============================================
# RAZORPAY API REQUEST
# ==============================================

def razorpay_request(method, path, data=None):

    key_id, key_secret = razorpay_keys()

    response = requests.request(
        method=method,
        url=f"{RAZORPAY_API}{path}",
        json=data,
        auth=(key_id, key_secret),
        timeout=(3, 10)
    )

    response.raise_for_status()

    return response.json()


# ==============================================
# CHECK CUSTOMER LOGIN AND TOKEN
# ==============================================

def checkout_user():

    user_id = session.get("id")

    if not user_id:
        abort(
            401,
            description="Please sign in again to continue."
        )

    expected_token = session.get("payment_token")

    submitted_token = request.headers.get(
        "X-Checkout-Token", ""
    )

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(
            expected_token,
            submitted_token
        )
    ):
        abort(
            403,
            description="Refresh the order page and try again."
        )

    return user_id


# ==============================================
# LOCK CUSTOMER ORDER
# ==============================================

def lock_customer_order(cursor, order_id, user_id):

    cursor.execute(
        """
        SELECT
            ORDERID,
            USERID,
            STATUS,
            RAZORPAY_ORDER_ID,
            RAZORPAY_PAYMENT_ID,
            PAYMENT_AMOUNT_PAISE
        FROM ORDERS
        WHERE ORDERID = %s
          AND USERID = %s
        FOR UPDATE
        """,
        (order_id, user_id)
    )

    order = cursor.fetchone()

    if order is None:
        abort(404, description="Order not found.")

    return order


# ==============================================
# SAVE CAPTURED PAYMENT
# ==============================================

def save_captured_payment(
    cursor,
    order_id,
    user_id,
    order,
    payment
):

    # Validate captured payment
    if (
        payment.get("status") != "captured"
        or payment.get("order_id") != order["RAZORPAY_ORDER_ID"]
        or payment.get("amount") != order["PAYMENT_AMOUNT_PAISE"]
        or payment.get("currency") != "INR"
    ):
        abort(
            400,
            description="Payment capture could not be confirmed."
        )

    payment_id = payment.get("id")

    if not payment_id:
        abort(
            400,
            description="Invalid payment details received."
        )

    # Check for duplicate payment
    cursor.execute(
        """
        SELECT
            PAYMENTID,
            USERID,
            ORDERID
        FROM PAYMENTS
        WHERE RAZORPAY_PAYMENT_ID = %s
        LIMIT 1
        """,
        (payment_id,)
    )

    existing_payment = cursor.fetchone()

    if existing_payment:

        # Do not allow a payment to be linked to another order
        if (
            existing_payment["USERID"] != user_id
            or existing_payment["ORDERID"] != order_id
        ):
            abort(
                409,
                description="This payment is already linked to another order."
            )

    else:

        # Convert paise into rupees
        amount_in_rupees = (
            Decimal(str(payment["amount"])) / Decimal("100")
        ).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP
        )

        # Insert payment record
        cursor.execute(
            """
            INSERT INTO PAYMENTS (
                USERID,
                ORDERID,
                METHOD,
                AMOUNT,
                RAZORPAY_PAYMENT_ID
            )
            VALUES (%s, %s, 'RAZORPAY', %s, %s)
            """,
            (
                user_id,
                order_id,
                amount_in_rupees,
                payment_id
            )
        )

    # Update order with Razorpay payment ID
    cursor.execute(
        """
        UPDATE ORDERS
        SET RAZORPAY_PAYMENT_ID = %s
        WHERE ORDERID = %s
          AND USERID = %s
        """,
        (
            payment_id,
            order_id,
            user_id
        )
    )


# ==============================================
# START PAYMENT
# ==============================================

@checkout.post("/orders/<int:order_id>/payment/start")
def start_payment(order_id):

    user_id = checkout_user()

    with DatabaseConnection() as connection:

        connection.start_transaction()

        try:

            with connection.cursor(
                dictionary=True,
                buffered=True
            ) as cursor:

                # Fetch and lock customer order
                order = lock_customer_order(
                    cursor,
                    order_id,
                    user_id
                )

                # Already paid
                if order["RAZORPAY_PAYMENT_ID"]:

                    connection.commit()

                    return jsonify({
                        "success": True,
                        "paid": True
                    })

                if order["STATUS"] != "PENDING":

                    abort(
                        409,
                        description="This order is unavailable for payment."
                    )

                gateway_order_id = order["RAZORPAY_ORDER_ID"]

                amount = order["PAYMENT_AMOUNT_PAISE"]

                # ==================================
                # REUSE EXISTING RAZORPAY ORDER
                # ==================================

                if gateway_order_id:

                    payments = razorpay_request(
                        "GET",
                        f"/orders/{gateway_order_id}/payments"
                    ).get("items", [])

                    # Recover previously captured payment
                    for payment in payments:

                        if payment.get("status") == "captured":

                            save_captured_payment(
                                cursor,
                                order_id,
                                user_id,
                                order,
                                payment
                            )

                            connection.commit()

                            return jsonify({
                                "success": True,
                                "paid": True
                            })

                    # Do not start another attempt while authorized
                    if any(
                        payment.get("status") == "authorized"
                        for payment in payments
                    ):

                        abort(
                            409,
                            description=(
                                "Payment is processing. "
                                "Please check again shortly."
                            )
                        )

                # ==================================
                # CREATE NEW RAZORPAY ORDER
                # ==================================

                else:

                    cursor.execute(
                        """
                        SELECT SUM(SUBTOTAL) AS total
                        FROM ORDER_DETAILS
                        WHERE ORDERID = %s
                        """,
                        (order_id,)
                    )

                    result = cursor.fetchone()

                    total = result["total"]

                    if (
                        total is None
                        or Decimal(str(total)) <= 0
                    ):

                        abort(
                            409,
                            description="This order has an invalid total."
                        )

                    # Convert rupees into paise
                    amount = int(
                        (
                            Decimal(str(total)) * Decimal("100")
                        ).quantize(
                            Decimal("1"),
                            rounding=ROUND_HALF_UP
                        )
                    )

                    # Create Razorpay order
                    gateway_order = razorpay_request(
                        "POST",
                        "/orders",
                        {
                            "amount": amount,
                            "currency": "INR",
                            "receipt": f"NEXORA-{order_id}"
                        }
                    )

                    gateway_order_id = gateway_order["id"]

                    # Save Razorpay order information
                    cursor.execute(
                        """
                        UPDATE ORDERS
                        SET
                            RAZORPAY_ORDER_ID = %s,
                            PAYMENT_AMOUNT_PAISE = %s
                        WHERE ORDERID = %s
                          AND USERID = %s
                        """,
                        (
                            gateway_order_id,
                            amount,
                            order_id,
                            user_id
                        )
                    )

                connection.commit()

            key_id, _ = razorpay_keys()

            return jsonify({
                "success": True,
                "paid": False,
                "key": key_id,
                "razorpay_order_id": gateway_order_id,
                "amount": amount,
                "currency": "INR"
            })

        except Exception:

            connection.rollback()
            raise


# ==============================================
# VERIFY PAYMENT SIGNATURE AND STATUS
# ==============================================

@checkout.post("/orders/<int:order_id>/payment/verify")
def verify_payment(order_id):

    user_id = checkout_user()

    data = request.get_json(silent=True) or {}

    payment_id = data.get("razorpay_payment_id", "")

    gateway_order_id = data.get(
        "razorpay_order_id", ""
    )

    signature = data.get(
        "razorpay_signature", ""
    )

    if not all([
        payment_id,
        gateway_order_id,
        signature
    ]):

        abort(
            400,
            description="Payment verification details are missing."
        )

    key_id, key_secret = razorpay_keys()

    with DatabaseConnection() as connection:

        connection.start_transaction()

        try:

            with connection.cursor(
                dictionary=True,
                buffered=True
            ) as cursor:

                order = lock_customer_order(
                    cursor,
                    order_id,
                    user_id
                )

                # Already verified payment
                if order["RAZORPAY_PAYMENT_ID"] == payment_id:

                    connection.commit()

                    return jsonify({
                        "success": True,
                        "paid": True,
                        "message": "Payment already verified."
                    })

                if order["STATUS"] != "PENDING":

                    abort(
                        409,
                        description="This order is unavailable."
                    )

                if (
                    not order["RAZORPAY_ORDER_ID"]
                    or gateway_order_id != order["RAZORPAY_ORDER_ID"]
                ):

                    abort(
                        400,
                        description="Invalid Razorpay order."
                    )

                # ==================================
                # VERIFY RAZORPAY SIGNATURE
                # ==================================

                message = (
                    f"{gateway_order_id}|{payment_id}"
                ).encode("utf-8")

                expected_signature = hmac.new(
                    key_secret.encode("utf-8"),
                    message,
                    hashlib.sha256
                ).hexdigest()

                if not hmac.compare_digest(
                    expected_signature,
                    signature
                ):

                    abort(
                        400,
                        description="Payment signature verification failed."
                    )

                # ==================================
                # FETCH PAYMENT FROM RAZORPAY
                # ==================================

                payment = razorpay_request(
                    "GET",
                    f"/payments/{payment_id}"
                )

                if (
                    payment.get("order_id") != gateway_order_id
                    or payment.get("amount") != order["PAYMENT_AMOUNT_PAISE"]
                    or payment.get("currency") != "INR"
                ):

                    abort(
                        400,
                        description="Payment details do not match the order."
                    )

                # ==================================
                # CAPTURE AUTHORIZED PAYMENT
                # ==================================

                if payment.get("status") == "authorized":

                    payment = razorpay_request(
                        "POST",
                        f"/payments/{payment_id}/capture",
                        {
                            "amount": order["PAYMENT_AMOUNT_PAISE"],
                            "currency": "INR"
                        }
                    )

                if payment.get("status") != "captured":

                    abort(
                        409,
                        description="Payment has not been captured yet."
                    )

                # ==================================
                # SAVE PAYMENT IN DATABASE
                # ==================================

                save_captured_payment(
                    cursor,
                    order_id,
                    user_id,
                    order,
                    payment
                )

                connection.commit()

                return jsonify({
                    "success": True,
                    "paid": True,
                    "message": "Payment verified successfully."
                })

        except Exception:

            connection.rollback()
            raise
