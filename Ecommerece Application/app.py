
import os
import re
import smtplib
from pathlib import Path
from datetime import timedelta

import bcrypt
from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for
)
from mysql.connector import Error, IntegrityError

from database.tables import createTables
from database.utilsDB import (
    AuthQueries,
    get_active_products,
    get_product_categories
)
from database.connection import DatabaseConnection
from utils import (
    send_verification_email,
    generate_otp,
    otp_hash
)


# --------------------------------------------------
# FLASK CONFIGURATION
# --------------------------------------------------

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)

app.secret_key = os.getenv("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError(
        "Set SECRET_KEY in .env before starting the app."
    )

app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

# Product image folder
(
    Path(app.static_folder) / "images" / "products"
).mkdir(parents=True, exist_ok=True)


# --------------------------------------------------
# HOME PAGE
# --------------------------------------------------

@app.route("/")
def home():
    try:
        featured_products = get_active_products()

        return render_template(
            "home.html",
            featured_products=featured_products[:4]
        )

    except Error:
        app.logger.exception("Error loading homepage products")
        flash("Unable to load products right now.", "danger")

        return render_template(
            "home.html",
            featured_products=[]
        )


# --------------------------------------------------
# SEND REGISTRATION OTP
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
        flash("Could not save the verification code.", "danger")
        return False

    if not saved:
        flash(
            "Please wait before requesting another code.",
            "warning"
        )
        return False

    try:
        send_verification_email(email, otp)

    except smtplib.SMTPAuthenticationError:
        app.logger.exception("Gmail rejected SMTP login")
        flash(
            "Gmail rejected the login. Check your App Password.",
            "danger"
        )
        return False

    except (KeyError, RuntimeError, ValueError):
        app.logger.exception("Invalid email configuration")
        flash(
            "Please check SMTP settings in your .env file.",
            "danger"
        )
        return False

    except OSError:
        app.logger.exception("Could not send registration OTP")
        flash("Email delivery failed. Please try again.", "danger")
        return False

    else:
        flash(
            "We sent a six-digit verification code to your email.",
            "success"
        )
        return True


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

    # Basic validation
    if not name or not email or not password:
        flash("Please fill in all required fields.", "danger")
        return redirect(url_for("register"))

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        flash("Please enter a valid email address.", "danger")
        return redirect(url_for("register"))

    if len(password) < 8:
        flash(
            "Password must contain at least 8 characters.",
            "warning"
        )
        return redirect(url_for("register"))

    if password != confirm_password:
        flash("Passwords do not match.", "danger")
        return redirect(url_for("register"))

    if request.form.get("terms") != "on":
        flash("Please accept the Terms & Conditions.", "warning")
        return redirect(url_for("register"))

    try:
        # Check whether email already exists
        existing_user = AuthQueries.getUserData(email)

        if existing_user:
            flash(
                "An account with this email already exists.",
                "warning"
            )
            return redirect(url_for("register"))

        # Hash password using bcrypt
        password_hash = bcrypt.hashpw(
            password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        # Insert user record
        user_id = AuthQueries.insertUserRecord(
            name,
            email,
            phone if phone else None,
            password_hash
        )

        # Store pending verification details
        session["pending_user_id"] = user_id
        session["pending_email"] = email

        # Send OTP
        send_registration_code(user_id, email)

        return redirect(url_for("verify"))

    except IntegrityError:
        flash(
            "This email address is already registered.",
            "warning"
        )
        return redirect(url_for("register"))

    except Error:
        app.logger.exception("Registration database error")
        flash(
            "Something went wrong during registration.",
            "danger"
        )
        return redirect(url_for("register"))


# --------------------------------------------------
# EMAIL VERIFICATION
# --------------------------------------------------

@app.route("/verify", methods=["GET", "POST"])
def verify():

    user_id = session.get("pending_user_id")
    email = session.get("pending_email")

    if not user_id or not email:
        flash(
            "Please register first to verify your email.",
            "warning"
        )
        return redirect(url_for("register"))

    if request.method == "GET":
        return render_template(
            "verify.html",
            email=email
        )

    otp = request.form.get("otp", "").strip()

    if not re.fullmatch(r"\d{6}", otp):
        flash(
            "Enter a valid six-digit verification code.",
            "danger"
        )
        return redirect(url_for("verify"))

    try:
        verified = AuthQueries.verifyCode(
            user_id,
            otp_hash(user_id, otp)
        )

        if verified:
            session.clear()

            flash(
                "Your email has been verified successfully. Please login.",
                "success"
            )

            return redirect(url_for("login"))

        flash(
            "Invalid or expired verification code.",
            "danger"
        )

        return redirect(url_for("verify"))

    except Error:
        app.logger.exception("OTP verification failed")
        flash(
            "Unable to verify your email right now.",
            "danger"
        )
        return redirect(url_for("verify"))


# --------------------------------------------------
# RESEND VERIFICATION OTP
# --------------------------------------------------

@app.route("/resend-verification", methods=["POST"])
def resend_verification():

    user_id = session.get("pending_user_id")
    email = session.get("pending_email")

    if not user_id or not email:
        flash(
            "Your verification session has expired.",
            "warning"
        )
        return redirect(url_for("register"))

    send_registration_code(user_id, email)

    return redirect(url_for("verify"))


# --------------------------------------------------
# LOGIN
# --------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "GET":
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    if not email or not password:
        flash(
            "Please enter your email and password.",
            "warning"
        )
        return redirect(url_for("login"))

    try:
        user = AuthQueries.getUserData(email)

        if not user:
            flash(
                "Invalid email or password.",
                "danger"
            )
            return redirect(url_for("login"))

        if not user["is_active"]:
            flash(
                "Your account is currently inactive.",
                "danger"
            )
            return redirect(url_for("login"))

        if not user["is_verified"]:
            session["pending_user_id"] = user["userid"]
            session["pending_email"] = user["email"]

            flash(
                "Please verify your email before logging in.",
                "warning"
            )
            return redirect(url_for("verify"))

        stored_password = user["hashpassword"]

        password_valid = bcrypt.checkpw(
            password.encode("utf-8"),
            stored_password.encode("utf-8")
        )

        if not password_valid:
            flash(
                "Invalid email or password.",
                "danger"
            )
            return redirect(url_for("login"))

        # Create authenticated session
        session.clear()

        session["id"] = user["userid"]
        session["username"] = user["username"]
        session["email"] = user["email"]
        session["role"] = user["role"]

        if request.form.get("remember") == "on":
            session.permanent = True

        flash(
            f"Welcome back, {user['username']}!",
            "success"
        )

        return redirect(url_for("home"))

    except Error:
        app.logger.exception("Login database error")
        flash(
            "Something went wrong during login.",
            "danger"
        )
        return redirect(url_for("login"))


# --------------------------------------------------
# PRODUCTS PAGE
# --------------------------------------------------


@app.route("/products")
def products():
    selected_category = request.args.get("category","").strip
    try:
        all_products = get_active_products()
        categories = get_product_categories()

        selected_category = request.args.get(
            "category", ""
        ).strip()

        search_query = request.args.get(
            "search", ""
        ).strip().lower()

        filtered_products = all_products

        if selected_category:
            filtered_products = [
                product for product in filtered_products
                if product["category"]
                and product["category"].lower() == selected_category.lower()
            ]

        if search_query:
            filtered_products = [
                product for product in filtered_products
                if search_query in product["name"].lower()
                or search_query in (product["category"] or "").lower()
            ]

        return render_template(
            "users/product.html",
            products=filtered_products,
            categories=categories,
            selected_category=selected_category,
            search_query=search_query
        )

    except Error:
        app.logger.exception("Could not load products")

        flash(
            "Unable to load products right now.",
            "danger"
        )

        return render_template(
            "users/product.html",
            products=[],
            categories=[],
            selected_category="",
            search_query=""
        )

# --------------------------------------------------
# PRODUCT DETAILS
# --------------------------------------------------

@app.route("/product/<int:product_id>")
def product_details(product_id):

    connection = None
    cursor = None

    try:
        connection = DatabaseConnection()

        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT
                PRODUCTID AS id,
                PRODUCTNAME AS name,
                DESCRIPTION AS description,
                CATEGORY AS category,
                QUANTITY AS quantity,
                SALEPRICE AS price,
                IMGNAME AS image_name,
                STOREDPATH AS image_path
            FROM PRODUCTS
            WHERE PRODUCTID = %s
            AND IS_ACTIVE = TRUE
            """,
            (product_id,)
        )

        product = cursor.fetchone()

        if not product:
            flash("Product not found.", "warning")
            return redirect(url_for("products"))

        return render_template(
            "user/product_details.html",
            product=product
        )

    except Error:
        app.logger.exception("Could not load product details")

        flash(
            "Unable to load product details.",
            "danger"
        )

        return redirect(url_for("products"))

    finally:
        if cursor:
            cursor.close()

        if connection:
            connection.close()


# --------------------------------------------------
# LOGOUT
# --------------------------------------------------

@app.route("/logout")
def logout():

    session.clear()

    flash(
        "You have been logged out successfully.",
        "success"
    )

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

import os
import re
import smtplib
from pathlib import Path
from datetime import timedelta

import bcrypt
from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for
)
from mysql.connector import Error, IntegrityError

from database.tables import createTables
from database.utilsDB import (
    AuthQueries,
    get_active_products,
    get_product_categories,
    get_product_by_id
)
from utils import (
    send_verification_email,
    generate_otp,
    otp_hash
)


# --------------------------------------------------
# FLASK CONFIGURATION
# --------------------------------------------------

load_dotenv(Path(__file__).with_name(".env"))

app = Flask(__name__)

app.secret_key = os.getenv("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError(
        "Set SECRET_KEY in .env before starting the app."
    )

app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

# Product image folder
(
    Path(app.static_folder) / "images" / "products"
).mkdir(parents=True, exist_ok=True)


# --------------------------------------------------
# HOME PAGE
# --------------------------------------------------

@app.route("/")
def home():
    try:
        featured_products = get_active_products()

        return render_template(
            "home.html",
            featured_products=featured_products[:4]
        )

    except Error:
        app.logger.exception("Error loading homepage products")
        flash("Unable to load products right now.", "danger")

        return render_template(
            "home.html",
            featured_products=[]
        )


# --------------------------------------------------
# SEND REGISTRATION OTP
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
        flash("Could not save the verification code.", "danger")
        return False

    if not saved:
        flash(
            "Please wait before requesting another code.",
            "warning"
        )
        return False

    try:
        send_verification_email(email, otp)

    except smtplib.SMTPAuthenticationError:
        app.logger.exception("Gmail rejected SMTP login")
        flash(
            "Gmail rejected the login. Check your App Password.",
            "danger"
        )
        return False

    except (KeyError, RuntimeError, ValueError):
        app.logger.exception("Invalid email configuration")
        flash(
            "Please check SMTP settings in your .env file.",
            "danger"
        )
        return False

    except OSError:
        app.logger.exception("Could not send registration OTP")
        flash("Email delivery failed. Please try again.", "danger")
        return False

    else:
        flash(
            "We sent a six-digit verification code to your email.",
            "success"
        )
        return True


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

    if not name or not email or not password:
        flash("Please fill in all required fields.", "danger")
        return redirect(url_for("register"))

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        flash("Please enter a valid email address.", "danger")
        return redirect(url_for("register"))

    if len(password) < 8:
        flash(
            "Password must contain at least 8 characters.",
            "warning"
        )
        return redirect(url_for("register"))

    if password != confirm_password:
        flash("Passwords do not match.", "danger")
        return redirect(url_for("register"))

    if request.form.get("terms") != "on":
        flash("Please accept the Terms & Conditions.", "warning")
        return redirect(url_for("register"))

    try:
        existing_user = AuthQueries.getUserData(email)

        if existing_user:
            flash(
                "An account with this email already exists.",
                "warning"
            )
            return redirect(url_for("register"))

        password_hash = bcrypt.hashpw(
            password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        user_id = AuthQueries.insertUserRecord(
            name,
            email,
            phone if phone else None,
            password_hash
        )

        session["pending_user_id"] = user_id
        session["pending_email"] = email

        send_registration_code(user_id, email)

        return redirect(url_for("verify"))

    except IntegrityError:
        flash(
            "This email address is already registered.",
            "warning"
        )
        return redirect(url_for("register"))

    except Error:
        app.logger.exception("Registration database error")
        flash(
            "Something went wrong during registration.",
            "danger"
        )
        return redirect(url_for("register"))


# --------------------------------------------------
# EMAIL VERIFICATION
# --------------------------------------------------

@app.route("/verify", methods=["GET", "POST"])
def verify():

    user_id = session.get("pending_user_id")
    email = session.get("pending_email")

    if not user_id or not email:
        flash(
            "Please register first to verify your email.",
            "warning"
        )
        return redirect(url_for("register"))

    if request.method == "GET":
        return render_template(
            "verify.html",
            email=email
        )

    otp = request.form.get("otp", "").strip()

    if not re.fullmatch(r"\d{6}", otp):
        flash(
            "Enter a valid six-digit verification code.",
            "danger"
        )
        return redirect(url_for("verify"))

    try:
        verified = AuthQueries.verifyCode(
            user_id,
            otp_hash(user_id, otp)
        )

        if verified:
            session.clear()

            flash(
                "Your email has been verified successfully. Please login.",
                "success"
            )

            return redirect(url_for("login"))

        flash(
            "Invalid or expired verification code.",
            "danger"
        )

        return redirect(url_for("verify"))

    except Error:
        app.logger.exception("OTP verification failed")
        flash(
            "Unable to verify your email right now.",
            "danger"
        )
        return redirect(url_for("verify"))


# --------------------------------------------------
# RESEND VERIFICATION OTP
# --------------------------------------------------

@app.route("/resend-verification", methods=["POST"])
def resend_verification():

    user_id = session.get("pending_user_id")
    email = session.get("pending_email")

    if not user_id or not email:
        flash(
            "Your verification session has expired.",
            "warning"
        )
        return redirect(url_for("register"))

    send_registration_code(user_id, email)

    return redirect(url_for("verify"))


# --------------------------------------------------
# LOGIN
# --------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "GET":
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    if not email or not password:
        flash(
            "Please enter your email and password.",
            "warning"
        )
        return redirect(url_for("login"))

    try:
        user = AuthQueries.getUserData(email)

        if not user:
            flash(
                "Invalid email or password.",
                "danger"
            )
            return redirect(url_for("login"))

        if not user["is_active"]:
            flash(
                "Your account is currently inactive.",
                "danger"
            )
            return redirect(url_for("login"))

        if not user["is_verified"]:
            session["pending_user_id"] = user["userid"]
            session["pending_email"] = user["email"]

            flash(
                "Please verify your email before logging in.",
                "warning"
            )
            return redirect(url_for("verify"))

        stored_password = user["hashpassword"]

        password_valid = bcrypt.checkpw(
            password.encode("utf-8"),
            stored_password.encode("utf-8")
        )

        if not password_valid:
            flash(
                "Invalid email or password.",
                "danger"
            )
            return redirect(url_for("login"))

        session.clear()

        session["id"] = user["userid"]
        session["username"] = user["username"]
        session["email"] = user["email"]
        session["role"] = user["role"]

        if request.form.get("remember") == "on":
            session.permanent = True

        flash(
            f"Welcome back, {user['username']}!",
            "success"
        )

        return redirect(url_for("products"))

    except Error:
        app.logger.exception("Login database error")
        flash(
            "Something went wrong during login.",
            "danger"
        )
        return redirect(url_for("login"))


# --------------------------------------------------
# PRODUCTS PAGE
# --------------------------------------------------

@app.route("/products")
def products():

    selected_category = request.args.get(
        "category", ""
    ).strip()

    search_query = request.args.get(
        "search", ""
    ).strip()

    try:
        filtered_products = get_active_products(
            category=selected_category,
            search=search_query
        )

        categories = get_product_categories()

        return render_template(
            "users/product.html",
            products=filtered_products,
            categories=categories,
            selected_category=selected_category,
            search_query=search_query
        )

    except Error:
        app.logger.exception("Could not load products")

        flash(
            "Unable to load products right now.",
            "danger"
        )

        return render_template(
            "users/product.html",
            products=[],
            categories=[],
            selected_category=selected_category,
            search_query=search_query
        )


# --------------------------------------------------
# PRODUCT DETAILS
# --------------------------------------------------

@app.route("/product/<int:product_id>")
def product_details(product_id):

    try:
        product = get_product_by_id(product_id)

        if not product:
            flash("Product not found.", "warning")
            return redirect(url_for("products"))

        return render_template(
            "user/product_details.html",
            product=product
        )

    except Error:
        app.logger.exception("Could not load product details")

        flash(
            "Unable to load product details.",
            "danger"
        )

        return redirect(url_for("products"))



import secrets
#--------------------------------------------------
# ADD TO CART AND VIEW CART
#--------------------------------------------------

@app.route("/cart/add/<int:product_id>", methods=["POST"])
def add_to_cart(product_id):

    # Check user login
    if not session.get("id"):
        flash("Login to add products to your cart.", "info")
        return redirect(url_for("login"))

    # Verify CSRF token
    expected_token = session.get("cart_token")
    submitted_token = request.form.get("cart_token", "")

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(
            expected_token,
            submitted_token
        )
    ):
        abort(400)

    # Fetch product from database
    try:
        product = get_product_by_id(product_id)

    except Error:
        app.logger.exception(
            "Could not load product %s for the cart",
            product_id
        )

        flash(
            "Could not add the product. Please try again.",
            "danger"
        )

        return redirect(
            url_for("product_details", product_id=product_id)
        )

    # Check product availability
    if product is None:
        abort(404)

    if product["price"] is None:
        flash(
            "This product does not have a price yet.",
            "warning"
        )

        return redirect(
            url_for("product_details", product_id=product_id)
        )

    # Get existing cart from session
    cart = session.get("cart", {})

    product_key = str(product_id)

    # Increase product quantity
    quantity = cart.get(product_key, 0) + 1

    # Check available stock
    if quantity > product["quantity"]:
        flash(
            "There is not enough stock to add another unit.",
            "warning"
        )

        return redirect(
            url_for("product_details", product_id=product_id)
        )

    # Update cart
    cart[product_key] = quantity

    # Reassign cart to session
    session["cart"] = cart   
    session.modified = True

    flash(
        f"{product['name']} added to cart.",
        "success"
    )

    return redirect(url_for("view_cart"))

# View Cart
@app.route("/cart")
def view_cart():

    # Login Check
    if not session.get("id"):
        flash("Login to view your cart.", "info")
        return redirect(url_for("login"))

    cart = session.get("cart", {})
    items = []
    total = Decimal("0.00")

    try:
        for product_key, quantity in cart.items():

            product = get_product_by_id(int(product_key))

            # Product availability and stock validation
            if (
                product is None
                or product["price"] is None
                or quantity > product["quantity"]
            ):
                items.append({
                    "name": product["name"] if product else "Unavailable product",
                    "quantity": quantity,
                    "available": False
                })
                continue

            # Price calculation
            price = Decimal(str(product["price"])).quantize(
                Decimal("0.01")
            )

            subtotal = price * quantity
            total += subtotal

            items.append({
                "name": product["name"],
                "quantity": quantity,
                "price": price,
                "subtotal": subtotal,
                "available": True
            }) #Sir told upto here

    except Exception:
        app.logger.exception("Could not load cart products.")
        flash("Something went wrong while loading your cart.", "danger")
        return redirect(url_for("home"))

    return render_template(
        "user/cart.html",
        items=items,
        total=total
    )
# --------------------------------------------------
# LOGOUT
# --------------------------------------------------

@app.route("/logout")
def logout():

    session.clear()

    flash(
        "You have been logged out successfully.",
        "success"
    )

    return redirect(url_for("home"))


# --------------------------------------------------
# RUN APPLICATION
# --------------------------------------------------

if __name__ == "__main__":

    print(createTables())

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=True,
        use_reloader=False
    )