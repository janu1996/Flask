
import os
import re
import smtplib
import uuid
import bcrypt

from pathlib import Path
from dotenv import load_dotenv

from flask import (
    Flask,
    flash,
    abort,
    redirect,
    render_template,
    request,
    session,
    url_for
)

from mysql.connector import Error, errorcode

from database import AuthQueries, createTables
from utils import (
    send_verification_email,
    generate_otp,
    otp_hash
)
from database.connection import DatabaseConnection


# --------------------------------------------------
# FLASK CONFIGURATION
# --------------------------------------------------

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)

# Flask session secret key
app.secret_key = os.getenv("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError(
        "Set SECRET_KEY in .env before starting the app."
    )

app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Create product image directory if it does not exist
(Path(app.static_folder) / "images" / "products").mkdir(
    parents=True,
    exist_ok=True
)


# --------------------------------------------------
# HOME PAGE
# --------------------------------------------------

@app.route("/")
def home():

    db = None
    cursor = None

    try:
        db = DatabaseConnection()
        cursor = db.cursor(dictionary=True)

        query = """
            SELECT
                PRODUCTID AS id,
                PRODUCTNAME AS name,
                DESCRIPTION AS description,
                CATEGORY AS category,
                QUANTITY AS quantity,
                SALEPRICE AS price,
                IMGNAME AS image_name
            FROM PRODUCTS
            WHERE IS_ACTIVE = TRUE
            ORDER BY PRODUCTID DESC
            LIMIT 4
        """

        cursor.execute(query)
        featured_products = cursor.fetchall()

        return render_template(
            "home.html",
            featured_products=featured_products
        )

    except Exception:
        app.logger.exception(
            "Unable to load homepage products"
        )

        return render_template(
            "home.html",
            featured_products=[]
        )

    finally:
        if cursor:
            cursor.close()

        if db:
            db.close()


# --------------------------------------------------
# REGISTRATION OTP
# --------------------------------------------------

def send_registration_code(user_id, email):

    otp = generate_otp()

    try:
        saved = AuthQueries.saveVerificationCode(
            user_id,
            otp_hash(user_id, otp)
        )

    except Error:
        app.logger.exception(
            "Could not save Registration OTP"
        )

        flash(
            "Could not save the code in MYSQL. "
            "Check the Flask terminal",
            "danger"
        )
        return

    if not saved:
        flash(
            "Use your latest code or wait for sometime",
            "warning"
        )
        return

    try:
        send_verification_email(email, otp)

    except smtplib.SMTPAuthenticationError:
        app.logger.exception(
            "Gmail Rejected the SMTP login"
        )

        flash(
            "Gmail rejected the login. Check App Password",
            "danger"
        )

    except (KeyError, RuntimeError, ValueError):
        app.logger.exception(
            "Invalid Email Configuration"
        )

        flash(
            "Check the SMTP Settings in .env",
            "danger"
        )

    except OSError:
        app.logger.exception(
            "Could not send registration OTP"
        )

        flash(
            "Email delivery failed",
            "danger"
        )

    else:
        flash(
            "We mailed you a six-digit verification code.",
            "success"
        )


# --------------------------------------------------
# REGISTER
# --------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "GET":
        return render_template("register.html")

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()

    password = request.form.get("password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not name or len(name) > 50 or len(phone) > 20:

        flash(
            "Enter a name up to 50 characters and a phone "
            "number up to 20 characters",
            "danger"
        )

        return redirect(url_for("register"))

    # Validate email format
    if len(email) > 50 or not re.fullmatch(
        r"[^\s@]+@[^\s@]+\.[^\s@]+",
        email
    ):

        flash(
            "Enter a valid email address",
            "danger"
        )

        return redirect(url_for("register"))

    if password != confirm_password:

        flash(
            "Passwords don't match",
            "danger"
        )

        return redirect(url_for("register"))

    if not password or len(password.encode("utf-8")) > 72:

        flash(
            "Password must contain between 1 and 72 bytes",
            "danger"
        )

        return redirect(url_for("register"))

    password_hash = bcrypt.hashpw(
        password.encode("utf-8"),
        bcrypt.gensalt()
    ).decode("ascii")

    try:

        user_id = AuthQueries.insertUserRecord(
            name,
            email,
            phone or None,
            password_hash
        )

    except Error as error:

        if error.errno == errorcode.ER_DUP_ENTRY:

            flash(
                "Email is already registered. Log in to continue",
                "info"
            )

            return redirect(url_for("login"))

        app.logger.exception(
            "Could not create a user"
        )

        flash(
            "Registration failed. Please try again",
            "danger"
        )

        return redirect(url_for("register"))

    session.clear()

    session["pending_verification"] = {
        "id": user_id,
        "email": email
    }

    send_registration_code(user_id, email)

    return redirect(url_for("verify"))


# --------------------------------------------------
# VERIFY EMAIL
# --------------------------------------------------

@app.route("/verify", methods=["GET", "POST"])
def verify():

    pending = session.get("pending_verification")

    if not pending:
        return redirect(url_for("login"))

    if request.method == "GET":

        return render_template(
            "verify.html",
            email=pending["email"]
        )

    code = request.form.get("otp", "").strip()

    if not re.fullmatch(r"[0-9]{6}", code):

        flash(
            "Enter the six-digit code from your email",
            "danger"
        )

        return redirect(url_for("verify"))

    user_id = pending["id"]

    try:

        verified = AuthQueries.verifyCode(
            user_id,
            otp_hash(user_id, code)
        )

    except Error:

        app.logger.exception(
            "Could not verify the user"
        )

        flash(
            "Verification failed. Please try again later",
            "danger"
        )

        return redirect(url_for("verify"))

    if not verified:

        flash(
            "The code is incorrect, expired or out of attempts",
            "danger"
        )

        return redirect(url_for("verify"))

    session.pop("pending_verification", None)

    flash(
        "Email verified. You can login",
        "success"
    )

    return redirect(url_for("login"))


# --------------------------------------------------
# RESEND OTP
# --------------------------------------------------

@app.post("/verify/resend")
def resend_verification():

    pending = session.get("pending_verification")

    if not pending:
        return redirect(url_for("login"))

    send_registration_code(
        pending["id"],
        pending["email"]
    )

    return redirect(url_for("verify"))


# --------------------------------------------------
# LOGIN
# --------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "GET":
        return render_template("login.html")

    email = request.form.get(
        "email",
        ""
    ).strip().lower()

    password = request.form.get(
        "password",
        ""
    ).encode("utf-8")

    try:

        user = AuthQueries.getUserData(email)

    except Error:

        app.logger.exception(
            "Could not lookup user"
        )

        flash(
            "Login is temporarily unavailable",
            "danger"
        )

        return redirect(url_for("login"))

    if (
        not user
        or not password
        or len(password) > 72
        or not bcrypt.checkpw(
            password,
            user["hashpassword"].encode("ascii")
        )
    ):

        flash(
            "Incorrect email or password",
            "danger"
        )

        return redirect(url_for("login"))

    if not user["is_active"]:

        flash(
            "This account is inactive",
            "danger"
        )

        return redirect(url_for("login"))

    role = user["role"].upper()

    session.clear()

    if not user["is_verified"]:

        if role == "USER":

            session["pending_verification"] = {
                "id": user["userid"],
                "email": user["email"]
            }

            send_registration_code(
                user["userid"],
                user["email"]
            )

            return redirect(url_for("verify"))

        flash(
            "This account requires setup",
            "danger"
        )

        return redirect(url_for("login"))

    session["id"] = user["userid"]
    session["name"] = user["username"]
    session["email"] = user["email"]
    session["role"] = role

    return redirect(url_for("products"))


# --------------------------------------------------
# PRODUCTS PAGE
# --------------------------------------------------

@app.route("/products")
def products():

    if "id" not in session:
        return redirect(url_for("login"))

    db = None
    cursor = None

    try:

        db = DatabaseConnection()
        cursor = db.cursor(dictionary=True)

        query = """
            SELECT
                PRODUCTID AS id,
                PRODUCTNAME AS name,
                DESCRIPTION AS description,
                CATEGORY AS category,
                QUANTITY AS quantity,
                SALEPRICE AS price,
                IMGNAME AS image_name
            FROM PRODUCTS
            WHERE IS_ACTIVE = TRUE
            ORDER BY PRODUCTID DESC
        """

        cursor.execute(query)

        products_list = cursor.fetchall()

        return render_template(
            "user/products.html",
            products=products_list,
            catalog_unavailable=False
        )

    except Exception:

        app.logger.exception(
            "Products loading failed"
        )

        return render_template(
            "user/products.html",
            products=[],
            catalog_unavailable=True
        )

    finally:

        if cursor:
            cursor.close()

        if db:
            db.close()


# --------------------------------------------------
# PRODUCT DETAILS
# --------------------------------------------------

@app.route("/product/<int:product_id>")
def product_details(product_id):

    if "id" not in session:
        return redirect(url_for("login"))

    db = None
    cursor = None

    try:

        db = DatabaseConnection()
        cursor = db.cursor(dictionary=True)

        query = """
            SELECT
                PRODUCTID AS id,
                PRODUCTNAME AS name,
                DESCRIPTION AS description,
                CATEGORY AS category,
                QUANTITY AS quantity,
                SALEPRICE AS price,
                STOREDPATH AS image_path
            FROM PRODUCTS
            WHERE PRODUCTID = %s
              AND IS_ACTIVE = TRUE
        """

        cursor.execute(
            query,
            (product_id,)
        )

        product = cursor.fetchone()

        if not product:
            abort(404)

        return render_template(
            "user/product_details.html",
            product=product
        )

    except Exception:

        app.logger.exception(
            "Unable to load product details"
        )

        abort(500)

    finally:

        if cursor:
            cursor.close()

        if db:
            db.close()


# --------------------------------------------------
# LOGOUT
# --------------------------------------------------

@app.route("/logout")
def logout():

    session.clear()

    return redirect(url_for("home"))


# --------------------------------------------------
# RUN APPLICATION
# --------------------------------------------------

if __name__ == "__main__":

    print(createTables())

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=True
    )
