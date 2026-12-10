'''
This Python script creates the Razorpay order from the saved order items,
reuses the gateway order on retry and verifies the payment on 
server
'''
import os,re
import hmac
import secrets
import requests
from flask import request,session,abort,Blueprint,current_app
from werkzeug.exceptions import HTTPException
from database.connection import DatabaseConnection
checkout = Blueprint("checkout",__name__)
RAZORPAY_API = "https://api.razorpay.com/v1"
@checkout.errorhandler(HTTPException)
def checkout_error(error):
    return {'error':error.description},error.code
@checkout.errorhandler(requests.RequestException)
def razorpay_unavailable(error):
    current_app.logger.warning(
        "Razorpay request failed : %s",type(error).__name__
    )
    return {"error":"Razorpay is temporarily "
    "unavailable.Try later"},502
def razorpay_keys():
    key_id = os.getenv("RAZORPAY_KEY_ID","")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET","")
    if not key_id.startswith("rzp_test") or not key_secret:
        abort(503,description="Configure the Razorpay Test Mode keys")
    return key_id,key_secret

def razorpay_request(method,path,data=None):
    response = requests.request(
        method,f"{RAZORPAY_API}{path}",
        json=data,auth=razorpay_keys(),
        timeout=(3,10),)
    response.raise_for_status()
    return response.json()

def checkout_user():
    user_id = session.get("id")
    if not user_id:
        abort(401,description="Sign in again to continue")
    expected = session.get("payment_token")
    submitted = request.headers.get("X-Checkout-Token","")
    if not expected or not secrets.compare_digest(
        expected.encode("utf-8"),submitted.encode("utf-8")
    ):
        abort(403,
              description="Refresh the Order Page and try again")
    return user_id

def lock_customer_order(cursor,order_id,user_id):
    cursor.execute(
        """SELECT STATUS,RAZORPAY_ORDER_ID,RAZORPAY_PAYMENT_ID,
        PAYMENT_AMOUNT_PAISE FROM ORDERS WHERE ORDERID = %s
        AND USERID = %s FOR UPDATE""",(order_id,user_id),
    )
    order= cursor.fetchone()
    if order is None:
        abort(404,description ="order not found")
    return order