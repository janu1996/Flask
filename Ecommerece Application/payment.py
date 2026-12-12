
import os
import re
import hmac
import secrets
import requests

from flask import (
    Blueprint,
    request,
    session,
    abort,
    current_app
)

from werkzeug.exceptions import HTTPException
from database.connection import DatabaseConnection


checkout = Blueprint("checkout", __name__)

RAZORPAY_API = "https://api.razorpay.com/v1"


# ==============================================
# ERROR HANDLING
# ==============================================

@checkout.errorhandler(HTTPException)
def checkout_error(error):
    return {"error": error.description}, error.code


@checkout.errorhandler(requests.RequestException)
def razorpay_error(error):

    current_app.logger.exception(
        "Razorpay API request failed"
    )

    return {
        "error": "Payment service is temporarily unavailable."
    }, 502


# ==============================================
# RAZORPAY KEYS
# ==============================================

def razorpay_keys():

    key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()

    if not key_id.startswith("rzp_test_") or not key_secret:

        abort(
            503,
            description="Configure Razorpay Test Mode keys."
        )

    return key_id, key_secret


def razorpay_request(method, path, data=None):

    key_id, key_secret = razorpay_keys()

    response = requests.request(
        method,
        f"{RAZORPAY_API}{path}",
        json=data,
        auth=(key_id, key_secret),
        timeout=(3, 10)
    )

    response.raise_for_status()

    return response.json()


# ==============================================
# USER AND TOKEN VALIDATION
# ==============================================

def checkout_user():

    user_id = session.get("id")

    if not user_id:
        abort(401, description="Please login again.")

    expected = session.get("payment_token")
    submitted = request.headers.get("X-Checkout-Token", "")

    if (
        not expected
        or not submitted
        or not secrets.compare_digest(
            expected.encode(),
            submitted.encode()
        )
    ):
        abort(
            403,
            description="Invalid checkout token. Refresh and retry."
        )

    return user_id


# ==============================================
# FETCH AND LOCK ORDER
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

    if not order:
        abort(404, description="Order not found.")

    return order


# ==============================================
# SAVE CAPTURED PAYMENT
# ==============================================

def save_captured_payment(cursor, order_id, order, payment):

    if (
        payment.get("status") != "captured"
        or payment.get("order_id") != order["RAZORPAY_ORDER_ID"]
        or payment.get("amount") != order["PAYMENT_AMOUNT_PAISE"]
        or payment.get("currency") != "INR"
    ):
        abort(
            409,
            description="Payment capture could not be confirmed."
        )

    cursor.execute(
        """
        UPDATE ORDERS
        SET RAZORPAY_PAYMENT_ID = %s,
            STATUS = 'PLACED'
        WHERE ORDERID = %s
          AND USERID = %s
          AND STATUS = 'PENDING'
          AND RAZORPAY_PAYMENT_ID IS NULL
        """,
        (
            payment["id"],
            order_id,
            order["USERID"]
        )
    )

    if cursor.rowcount != 1:
        abort(
            409,
            description="Could not update payment status."
        )


# ==============================================
# START PAYMENT
# ==============================================

@checkout.post("/orders/<int:order_id>/payment/start")
def start_payment(order_id):

    user_id = checkout_user()

    connection = DatabaseConnection()

    try:

        connection.start_transaction()

        with connection.cursor(
            dictionary=True,
            buffered=True
        ) as cursor:

            order = lock_customer_order(
                cursor,
                order_id,
                user_id
            )

            if order["RAZORPAY_PAYMENT_ID"]:
                connection.commit()
                return {"paid": True}

            if order["STATUS"] != "PENDING":
                abort(
                    409,
                    description="This order is not available for payment."
                )

            gateway_order_id = order["RAZORPAY_ORDER_ID"]
            amount = order["PAYMENT_AMOUNT_PAISE"]

            # ----------------------------------
            # REUSE EXISTING RAZORPAY ORDER
            # ----------------------------------

            if gateway_order_id:

                payments = razorpay_request(
                    "GET",
                    f"/orders/{gateway_order_id}/payments"
                ).get("items", [])

                for payment in payments:

                    if payment.get("status") == "captured":

                        save_captured_payment(
                            cursor,
                            order_id,
                            order,
                            payment
                        )

                        connection.commit()

                        return {"paid": True}

                if any(
                    payment.get("status") == "authorized"
                    for payment in payments
                ):
                    abort(
                        409,
                        description="Payment is processing. Check again shortly."
                    )

            # ----------------------------------
            # CREATE NEW RAZORPAY ORDER
            # ----------------------------------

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

                if not result or result["total"] is None:
                    abort(
                        409,
                        description="Order total is invalid."
                    )

                from decimal import Decimal, ROUND_HALF_UP

                total = Decimal(
                    str(result["total"])
                ).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP
                )

                if total <= 0:
                    abort(
                        409,
                        description="Invalid order amount."
                    )

                amount = int(total * 100)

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

                cursor.execute(
                    """
                    UPDATE ORDERS
                    SET RAZORPAY_ORDER_ID = %s,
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

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    key_id, _ = razorpay_keys()

    return {
        "paid": False,
        "key": key_id,
        "razorpay_order_id": gateway_order_id,
        "amount": amount,
        "currency": "INR"
    }


# ==============================================
# VERIFY PAYMENT
# ==============================================

@checkout.post("/orders/<int:order_id>/payment/verify")
def verify_payment(order_id):

    user_id = checkout_user()

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        abort(400, description="Invalid payment response.")

    payment_id = payload.get("razorpay_payment_id")
    signature = payload.get("razorpay_signature")
    submitted_order_id = payload.get("razorpay_order_id")

    if (
        not isinstance(payment_id, str)
        or not re.fullmatch(r"pay_[A-Za-z0-9]+", payment_id)
        or not isinstance(signature, str)
        or not re.fullmatch(r"[0-9a-f]{64}", signature)
        or not isinstance(submitted_order_id, str)
    ):
        abort(400, description="Invalid payment response.")

    connection = DatabaseConnection()

    try:

        connection.start_transaction()

        with connection.cursor(
            dictionary=True,
            buffered=True
        ) as cursor:

            order = lock_customer_order(
                cursor,
                order_id,
                user_id
            )

            gateway_order_id = order["RAZORPAY_ORDER_ID"]

            if (
                not gateway_order_id
                or submitted_order_id != gateway_order_id
            ):
                abort(
                    400,
                    description="Payment belongs to a different order."
                )

            # Verify signature
            _, key_secret = razorpay_keys()

            expected_signature = hmac.new(
                key_secret.encode(),
                f"{gateway_order_id}|{payment_id}".encode(),
                "sha256"
            ).hexdigest()

            if not hmac.compare_digest(
                expected_signature,
                signature
            ):
                abort(
                    400,
                    description="Payment signature verification failed."
                )

            # Already verified
            if order["RAZORPAY_PAYMENT_ID"] == payment_id:
                connection.commit()
                return {"paid": True}

            if order["RAZORPAY_PAYMENT_ID"]:
                abort(
                    409,
                    description="Another payment is already recorded."
                )

            if order["STATUS"] != "PENDING":
                abort(
                    409,
                    description="Order is not available for payment."
                )

            # Verify payment directly with Razorpay
            payment = razorpay_request(
                "GET",
                f"/payments/{payment_id}"
            )

            if payment.get("id") != payment_id:
                abort(
                    409,
                    description="Invalid Razorpay payment."
                )

            if payment.get("status") == "authorized":
                abort(
                    409,
                    description="Payment is still processing."
                )

            save_captured_payment(
                cursor,
                order_id,
                order,
                payment
            )

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    return {"paid": True}
