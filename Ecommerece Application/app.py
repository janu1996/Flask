import os
import re
import smtplib
import secrets

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from hashlib import sha256

import bcrypt
from dotenv import load_dotenv

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for
)

from payment import checkout #Razorpay integration

from mysql.connector import Error, IntegrityError, errorcode

from database.tables import createTables

from database.utilsDB import (
    AuthQueries,
    get_active_products,
    get_product_by_id,
    get_product_categories,
    create_pending_order,
    get_customer_order,
    get_customer_orders,
    get_order_invoice_items,
    get_order_items_for_reorder,
    hide_customer_order
)

from utils import (
    send_verification_email,
    send_password_reset_email,
    generate_otp,
    otp_hash
)     

#Operates on raw bytes rather than text
# ==================================================
# FLASK CONFIGURATION
# ==================================================

load_dotenv(Path(__file__).with_name(".env"))
from admin import admin
app = Flask(__name__)

app.register_blueprint(checkout)
app.register_blueprint(admin)
app.secret_key = os.getenv("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError(
        "Set SECRET_KEY in .env before starting the app."
    )

app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

# Ensure product image directory exists
(Path(app.static_folder) / "images" / "products").mkdir(
    parents=True,
    exist_ok=True
)


# ==================================================
# PRODUCT IMAGE HELPER
# ==================================================
def product_image_filename(product):
    if not product:
        return None

    static_root = Path(app.static_folder)

    image_path = str(product.get("image_path") or "").strip()
    image_name = str(product.get("image_name") or "").strip()

    candidates = []

    for value in (image_path, image_name):
        if not value:
            continue

        value = value.replace("\\", "/")

        if value.startswith(("http://", "https://")):
            continue

        if "static/" in value:
            value = value.split("static/", 1)[1]

        value = value.lstrip("/")

        if value.startswith("images/"):
            candidates.append(value)
        else:
            filename = value.rsplit("/", 1)[-1]
            if filename:
                candidates.append("images/products/" + filename)

    for relative_path in candidates:
        full_path = static_root / relative_path

        if full_path.is_file():
            return relative_path

    return None


app.jinja_env.globals["product_image_filename"] = product_image_filename


# ==================================================
# NAVBAR CONTEXT PROCESSOR
# ==================================================

@app.context_processor
def inject_nav_counts():

    cart = session.get("cart", {})
    wishlist = session.get("wishlist", [])

    cart_count = sum(
        int(quantity) for quantity in cart.values()
    )

    wishlist_count = len(wishlist)

    if session.get("id"):

        session.setdefault(
            "cart_token",
            secrets.token_urlsafe(32)
        )

        session.setdefault(
            "wishlist_token",
            secrets.token_urlsafe(32)
        )

    return {
        "cart_count": cart_count,
        "wishlist_count": wishlist_count
    }


# ==================================================
# HOME
# ==================================================

@app.route("/")
def home():

    try:

        featured_products = get_active_products()

        return render_template(
            "home.html",
            featured_products=featured_products[:4]
        )

    except Error:

        app.logger.exception(
            "Error loading homepage products"
        )

        flash(
            "Unable to load products right now.",
            "danger"
        )

        return render_template(
            "home.html",
            featured_products=[]
        )


# ==================================================
# REGISTRATION OTP HELPER
# ==================================================

def send_registration_code(user_id, email):

    otp = generate_otp()

    try:

        saved = AuthQueries.saveVerificationCode(
            user_id,
            otp_hash(user_id, otp)
        )

        if not saved:

            flash(
                "Please wait before requesting another verification code.",
                "warning"
            )

            return False

        send_verification_email(email, otp)

        flash(
            "A six-digit verification code has been sent to your email.",
            "success"
        )

        return True

    except smtplib.SMTPAuthenticationError:

        app.logger.exception(
            "SMTP authentication failed"
        )

        flash(
            "Email service rejected the login. Check your App Password.",
            "danger"
        )

    except (KeyError, RuntimeError, ValueError):

        app.logger.exception(
            "Email configuration error"
        )

        flash(
            "Please check your email settings in the .env file.",
            "danger"
        )

    except (OSError, Error):

        app.logger.exception(
            "Could not send or save registration OTP"
        )

        flash(
            "Unable to send the verification code. Please try again.",
            "danger"
        )

    return False


# ==================================================
# REGISTER
# ==================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "GET":
        return render_template("register.html")

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()

    password = request.form.get("password", "")
    confirm_password = request.form.get(
        "confirm_password",
        ""
    )

    if (
        not name
        or not email
        or not password
        or not confirm_password
    ):

        flash(
            "Please fill in all required fields.",
            "danger"
        )

        return redirect(url_for("register"))

    if not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+",
        email
    ):

        flash(
            "Please enter a valid email address.",
            "danger"
        )

        return redirect(url_for("register"))

    if len(password) < 8:

        flash(
            "Password must contain at least 8 characters.",
            "warning"
        )

        return redirect(url_for("register"))

    if password != confirm_password:

        flash(
            "Passwords do not match.",
            "danger"
        )

        return redirect(url_for("register"))

    if request.form.get("terms") != "on":

        flash(
            "Please accept the Terms & Conditions.",
            "warning"
        )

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

        if not user_id:

            flash(
                "Unable to create your account. Please try again.",
                "danger"
            )

            return redirect(url_for("register"))

        session["pending_user_id"] = user_id
        session["pending_email"] = email

        send_registration_code(
            user_id,
            email
        )

        return redirect(url_for("verify"))

    except IntegrityError:

        flash(
            "This email address is already registered.",
            "warning"
        )

        return redirect(url_for("register"))

    except Error:

        app.logger.exception(
            "Registration database error"
        )

        flash(
            "Something went wrong during registration.",
            "danger"
        )

        return redirect(url_for("register"))


# ==================================================
# EMAIL VERIFICATION
# ==================================================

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

        app.logger.exception(
            "OTP verification failed"
        )

        flash(
            "Unable to verify your email right now.",
            "danger"
        )

        return redirect(url_for("verify"))


# ==================================================
# RESEND VERIFICATION OTP
# ==================================================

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

    send_registration_code(
        user_id,
        email
    )

    return redirect(url_for("verify"))


# ==================================================
# LOGIN
# ==================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "GET":
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "").encode("utf-8")

    if not email or not password:
        flash("Please enter your email and password.", "warning")
        return redirect(url_for("login"))

    if len(password) > 72:
        flash("Incorrect email or password.", "danger")
        return redirect(url_for("login"))

    try:
        user = AuthQueries.getUserData(email)

    except Error:
        app.logger.exception("Could not look up user")
        flash("Login is temporarily unavailable.", "danger")
        return redirect(url_for("login"))

    if not user:
        flash("Incorrect email or password.", "danger")
        return redirect(url_for("login"))

    if not user["is_active"]:
        flash("This account is inactive.", "danger")
        return redirect(url_for("login"))

    if not user["is_verified"]:

        session.clear()

        session["pending_user_id"] = user["userid"]
        session["pending_email"] = user["email"]

        if user["role"].upper() == "USER":
            send_registration_code(
                user["userid"],
                user["email"]
            )

        flash(
            "Please verify your email before logging in.",
            "warning"
        )

        return redirect(url_for("verify"))

    stored_hash = user["hashpassword"]

    if isinstance(stored_hash, str):
        stored_hash = stored_hash.encode("ascii")

    try:
        password_valid = bcrypt.checkpw(
            password,
            stored_hash
        )
    except (ValueError, TypeError):
        password_valid = False

    if not password_valid:
        flash("Incorrect email or password.", "danger")
        return redirect(url_for("login"))

    role = user["role"].upper()

    # CLEAR OLD SESSION
    session.clear()

    # CREATE NEW SESSION
    session["id"] = user["userid"]
    session["name"] = user["username"]
    session["username"] = user["username"]
    session["email"] = user["email"]
    session["role"] = role

    # REMEMBER ME
    if request.form.get("remember") == "on":
        session.permanent = True

    flash(
        f"Welcome back, {user['username']}!",
        "success"
    )

    # ROLE-BASED REDIRECTION
    if role == "ADMIN":
        return redirect(url_for("admin.dashboard"))

    return redirect(url_for("products"))


# ==================================================
# FORGOT PASSWORD
# ==================================================

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():

    if request.method == "GET":
        return render_template("forgot_password.html")

    email = request.form.get("email", "").strip().lower()

    if not email:
        flash("Please enter your registered email.", "warning")
        return redirect(url_for("forgot_password"))

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        flash("Please enter a valid email address.", "danger")
        return redirect(url_for("forgot_password"))

    try:
        user = AuthQueries.getUserData(email)

        # Do not disclose whether an email is registered.
        if (
            not user
            or not user["is_active"]
            or not user["is_verified"]
            or user["role"] != "USER"
        ):
            flash(
                "If the account is eligible, a reset OTP will be sent.",
                "info"
            )
            return redirect(url_for("forgot_password"))

        user_id = user["userid"]
        otp = generate_otp()
        hashed_otp = otp_hash(user_id, otp)

        saved = AuthQueries.savePasswordResetCode(
            user_id,
            hashed_otp
        )

        if not saved:
            flash(
                "Please wait before requesting another reset OTP.",
                "warning"
            )
            return redirect(url_for("forgot_password"))

        try:
            send_password_reset_email(email, otp)
        except Exception:
            app.logger.exception(
                "Password reset email could not be sent"
            )
            flash(
                "Unable to send the reset email. Please try again later.",
                "danger"
            )
            return redirect(url_for("forgot_password"))

        session["reset_user_id"] = user_id
        session["reset_email"] = email

        flash(
            "A six-digit password reset OTP has been sent to your email.",
            "success"
        )

        return redirect(url_for("reset_password"))

    except Error:
        app.logger.exception("Forgot password database error")
        flash(
            "Something went wrong. Please try again.",
            "danger"
        )
        return redirect(url_for("forgot_password"))

    except RuntimeError:
        app.logger.exception("Password reset configuration error")
        flash(
            "Email configuration is incomplete. Check your .env file.",
            "danger"
        )
        return redirect(url_for("forgot_password"))


# ==================================================
# RESET PASSWORD
# ==================================================


@app.route("/reset-password", methods=["GET", "POST"])
def reset_password():

    user_id = session.get("reset_user_id")
    email = session.get("reset_email")

    if not user_id or not email:
        flash(
            "Please request a password reset OTP first.",
            "warning"
        )
        return redirect(url_for("forgot_password"))

    if request.method == "GET":
        return render_template(
            "reset_password.html",
            email=email
        )

    otp = request.form.get("otp", "").strip()
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not re.fullmatch(r"\d{6}", otp):
        flash("Enter a valid six-digit OTP.", "danger")
        return redirect(url_for("reset_password"))

    if len(new_password) < 8:
        flash(
            "Password must contain at least 8 characters.",
            "warning"
        )
        return redirect(url_for("reset_password"))

    if new_password != confirm_password:
        flash("Passwords do not match.", "danger")
        return redirect(url_for("reset_password"))

    try:
        password_hash = bcrypt.hashpw(
            new_password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        result = AuthQueries.resetPassword(
            user_id,
            otp_hash(user_id, otp),
            password_hash
        )

        if result == "success":
            session.pop("reset_user_id", None)
            session.pop("reset_email", None)

            flash(
                "Password reset successfully. Please login with your new password.",
                "success"
            )
            return redirect(url_for("login"))

        if result == "invalid":
            flash(
                "Incorrect OTP. Please check and try again.",
                "danger"
            )
        else:
            flash(
                "OTP expired or maximum attempts reached. Request a new OTP.",
                "warning"
            )

        return redirect(url_for("reset_password"))

    except Error as e:
        app.logger.exception("Password reset database error")

        print("\n========== RESET PASSWORD ERROR ==========")
        print("MySQL Error:", repr(e))
        print("===========================================\n")

        flash(
            f"Database error: {str(e)}",
            "danger"
        )
        return redirect(url_for("reset_password"))

    except Exception as e:
        app.logger.exception("Password reset failed")

        print("\n========== RESET PASSWORD ERROR ==========")
        print("Error:", repr(e))
        print("===========================================\n")

        flash(
            "Unable to reset password. Please try again.",
            "danger"
        )
        return redirect(url_for("reset_password"))

# ==================================================
# PRODUCTS
# ==================================================

@app.route("/products")
def products():

    selected_category = request.args.get(
        "category",
        ""
    ).strip()

    search_query = request.args.get(
        "search",
        ""
    ).strip()

    try:

        filtered_products = get_active_products(
            category=selected_category,
            search=search_query
        )

        categories = get_product_categories()

        return render_template(
            "user/product.html",
            products=filtered_products,
            categories=categories,
            selected_category=selected_category,
            search_query=search_query,
            catalog_unavailable=False
        )

    except Error:

        app.logger.exception(
            "Could not load products"
        )

        flash(
            "Unable to load products right now.",
            "danger"
        )

        return render_template(
            "user/product.html",
            products=[],
            categories=[],
            selected_category=selected_category,
            search_query=search_query,
            catalog_unavailable=True
        )


# ==================================================
# PRODUCT DETAILS
# ==================================================

@app.route("/product/<int:product_id>")
def product_details(product_id):

    try:

        product = get_product_by_id(product_id)

        if not product:

            flash(
                "Product not found.",
                "warning"
            )

            return redirect(url_for("products"))

        if session.get("id"):

            session.setdefault(
                "cart_token",
                secrets.token_urlsafe(32)
            )

            session.setdefault(
                "wishlist_token",
                secrets.token_urlsafe(32)
            )

        cart = session.get("cart", {})

        cart_quantity = int(
            cart.get(str(product_id), 0)
        )

        remaining_to_add = max(
            0,
            int(product["quantity"]) - cart_quantity
        )

        return render_template(
            "user/product_details.html",
            product=product,
            cart_token=session.get("cart_token", ""),
            cart_quantity=cart_quantity,
            remaining_to_add=remaining_to_add
        )

    except (Error, ValueError, TypeError):

        app.logger.exception(
            "Could not load product details"
        )

        flash(
            "Unable to load product details.",
            "danger"
        )

        return redirect(url_for("products"))


# ==================================================
# ADD TO CART
# ==================================================
@app.route("/cart/add/<int:product_id>", methods=["POST"])
def add_to_cart(product_id):

    if not session.get("id"):
        flash("Please login to add products to your cart.", "info")
        return redirect(url_for("login"))

    expected_token = session.get("cart_token")
    submitted_token = request.form.get("cart_token", "")

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(expected_token, submitted_token)
    ):
        abort(400)

    try:
        product = get_product_by_id(product_id)

        if not product:
            flash("Product is no longer available.", "warning")
            return redirect(url_for("products"))

        if product.get("price") is None:
            flash("Product price is unavailable.", "warning")
            return redirect(url_for("product_details", product_id=product_id))

        stock = int(product.get("quantity") or 0)

        if stock <= 0:
            flash("This product is out of stock.", "warning")
            return redirect(url_for("product_details", product_id=product_id))

        cart = session.get("cart", {})
        if not isinstance(cart, dict):
            cart = {}

        product_key = str(product_id)
        current_quantity = int(cart.get(product_key, 0))

        if current_quantity >= stock:
            flash("Maximum available stock reached.", "warning")
            return redirect(url_for("product_details", product_id=product_id))

        cart[product_key] = current_quantity + 1
        session["cart"] = cart
        session.modified = True

        flash(f"{product['name']} added to your cart.", "success")
        return redirect(url_for("view_cart"))

    except (Error, ValueError, TypeError):
        app.logger.exception("Add to cart failed")
        flash("Unable to add this product. Please try again.", "danger")
        return redirect(url_for("products"))

# ==================================================
# VIEW CART
# ==================================================
@app.route("/cart")
def view_cart():

    if not session.get("id"):
        flash("Please login to view your cart.", "info")
        return redirect(url_for("login"))
    if "cart_token" not in session:
        session["cart_token"] = secrets.token_urlsafe
    cart = session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}

    items = []
    total = Decimal("0.00")

    try:
        for product_key, quantity_value in list(cart.items()):

            try:
                product_id = int(product_key)
                quantity = int(quantity_value)
            except (ValueError, TypeError):
                cart.pop(product_key, None)
                continue

            if quantity <= 0:
                cart.pop(product_key, None)
                continue

            product = get_product_by_id(product_id)

            if not product:
                cart.pop(product_key, None)
                continue

            stock = int(product.get("quantity") or 0)
            price_value = product.get("price")

            available = (
                price_value is not None
                and stock > 0
                and quantity <= stock
            )

            price = Decimal(str(price_value or "0")).quantize(
                Decimal("0.01")
            )

            subtotal = price * quantity if available else Decimal("0.00")

            if available:
                total += subtotal

            items.append({
                "id": product["id"],
                "name": product["name"],
                "quantity": quantity,
                "price": price,
                "subtotal": subtotal,
                "image_name": product.get("image_name"),
                "image_path": product.get("image_path"),
                "image_filename": product_image_filename(product),
                "available": available
            })

        session["cart"] = cart
        session.modified = True

    except (Error, ValueError, TypeError):
        app.logger.exception("Could not load cart")
        flash("Unable to load your cart. Please try again.", "danger")
        return redirect(url_for("products"))

    cart_count = sum(int(quantity) for quantity in cart.values())

    return render_template(
        "user/cart.html",
        items=items,
        total=total,
        cart_count=cart_count
    )

# ==================================================
# UPDATE CART QUANTITY
# ==================================================
@app.route("/cart/update/<int:product_id>", methods=["POST"])
def update_cart(product_id):

    if not session.get("id"):
        flash("Please login to update your cart.", "info")
        return redirect(url_for("login"))

    expected_token = session.get("cart_token")
    submitted_token = request.form.get("cart_token", "")

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(expected_token, submitted_token)
    ):
        abort(400)

    action = request.form.get("action", "")

    if action not in ("increase", "decrease", "remove"):
        abort(400)

    cart = session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}

    product_key = str(product_id)
    current_quantity = int(cart.get(product_key, 0))

    if current_quantity <= 0:
        flash("Product not found in your cart.", "warning")
        return redirect(url_for("view_cart"))

    if action == "remove":
        cart.pop(product_key, None)
        flash("Product removed from your cart.", "info")

    elif action == "decrease":
        if current_quantity > 1:
            cart[product_key] = current_quantity - 1
            flash("Cart quantity decreased.", "success")
        else:
            cart.pop(product_key, None)
            flash("Product removed from your cart.", "info")

    elif action == "increase":
        try:
            product = get_product_by_id(product_id)

            if not product:
                cart.pop(product_key, None)
                flash("Product is no longer available.", "warning")

            elif current_quantity + 1 > int(product.get("quantity") or 0):
                flash("Maximum available stock reached.", "warning")

            else:
                cart[product_key] = current_quantity + 1
                flash("Cart quantity increased.", "success")

        except (Error, ValueError, TypeError):
            app.logger.exception("Cart quantity update failed")
            flash("Unable to update cart quantity.", "danger")

    session["cart"] = cart
    session.modified = True

    return redirect(url_for("view_cart"))


# ==============================================
# ORDER ROUTES
# ==============================================

# PLACE ORDER
@app.route('/orders', methods=['POST'])
def place_order():
    """Create a pending order from the customer's cart."""

    user_id = session.get("id")

    # Check login
    if not user_id:
        return redirect(url_for("login"))

    # Get cart
    cart = session.get("cart", {})

    if not cart:
        flash(
            "Add a product before placing an order.",
            "info"
        )
        return redirect(url_for("view_cart"))

    # Validate cart token
    expected_token = session.get("cart_token")
    submitted_token = request.form.get("cart_token", "")

    if (
        not isinstance(expected_token, str)
        or not isinstance(submitted_token, str)
        or not expected_token
        or not submitted_token
        or not secrets.compare_digest(
            expected_token,
            submitted_token
        )
    ):
        abort(400)

    # Generate checkout key
    checkout_key = sha256(
        expected_token.encode("utf-8")
    ).hexdigest()

    # Create pending order
    try:

        order_id = create_pending_order(
            user_id,
            cart,
            checkout_key
        )

    except ValueError as error:

        flash(str(error), "warning")
        return redirect(url_for("view_cart"))

    except Error:

        app.logger.exception(
            "Could not create order for user %s",
            user_id
        )

        flash(
            "Could not place the order. Please try again.",
            "danger"
        )

        return redirect(url_for("view_cart"))

    # Clear cart after successful order creation
    session.pop("cart", None)
    session.pop("cart_token", None)

    # Generate payment token
    session["payment_token"] = secrets.token_urlsafe(32)

    # Debug session values before redirect
    for key, value in session.items():

        app.logger.info(
            "SESSION DEBUG: %s = %s",
            key,
            type(value).__name__
        )

        if callable(value):
            app.logger.error(
                "FUNCTION FOUND IN SESSION: %s",
                key
            )

    # Redirect to order confirmation
    return redirect(
        url_for(
            "order_confirmation",
            order_id=order_id
        )
    )


# ==============================================
# ORDER CONFIRMATION
# ==============================================

@app.route('/orders/<int:order_id>/confirmation')
def order_confirmation(order_id):
    """Display order confirmation and payment options."""

    user_id = session.get("id")

    # Check login
    if not user_id:
        return redirect(url_for("login"))

    # Fetch customer order
    try:

        order = get_customer_order(
            order_id,
            user_id
        )

    except Error:

        app.logger.exception(
            "Could not load order %s",
            order_id
        )

        abort(503)

    # Check order ownership and existence
    if order is None:
        abort(404)

    # Generate payment token if not available
    payment_token = session.get("payment_token")

    if not isinstance(payment_token, str) or not payment_token:

        payment_token = secrets.token_urlsafe(32)

        session["payment_token"] = payment_token

    # Debug session values
    for key, value in session.items():

        app.logger.info(
            "CONFIRMATION SESSION: %s = %s",
            key,
            type(value).__name__
        )

        if callable(value):
            app.logger.error(
                "FUNCTION FOUND IN SESSION: %s",
                key
            )

    return render_template(
        "user/order_confirmation.html",
        order=order,
        payment_token=payment_token
    )



# ==================================================
# ORDER HISTORY
# ==================================================

@app.route("/orders", methods=["GET"])
def order_history():

    user_id = session.get("id")

    # Check user login
    if not user_id:

        flash(
            "Please login to view your orders.",
            "info"
        )

        return redirect(url_for("login"))

    try:

        # Fetch ALL orders belonging to logged-in user
        orders = get_customer_orders(user_id)

        return render_template(
            "user/order_history.html",
            orders=orders
        )

    except Error:

        app.logger.exception(
            "Could not load customer order history."
        )

        flash(
            "Unable to load your orders right now.",
            "danger"
        )

        return redirect(url_for("products"))


# ==================================================
# ORDER INVOICE
# ==================================================

@app.route(
    "/orders/<int:order_id>/invoice",
    methods=["GET"]
)
def order_invoice(order_id):

    user_id = session.get("id")

    # Check user login
    if not user_id:

        flash(
            "Please login to view your invoice.",
            "info"
        )

        return redirect(url_for("login"))

    try:

        # Fetch specific order belonging to logged-in user
        order = get_customer_order(
            order_id,
            user_id
        )

        # Check order and payment status
        if not order or not order.get("payment_id"):

            abort(404)

        # Fetch invoice products
        items = get_order_invoice_items(
            order_id,
            user_id
        )

        if not items:

            abort(404)

        return render_template(
            "user/invoice.html",
            order=order,
            items=items
        )

    except Error:

        app.logger.exception(
            "Could not generate order invoice."
        )

        flash(
            "Unable to generate your invoice right now.",
            "danger"
        )

        return redirect(url_for("order_history"))


#-----------Extra Feature--------------------------
# ==================================================
# TOGGLE WISHLIST
# ==================================================

@app.route(
    "/wishlist/toggle/<int:product_id>",
    methods=["POST"]
)
def toggle_wishlist(product_id):

    if not session.get("id"):

        flash(
            "Login to manage your wishlist.",
            "info"
        )

        return redirect(url_for("login"))

    expected_token = session.get("wishlist_token")

    submitted_token = request.form.get(
        "wishlist_token",
        ""
    )

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(
            expected_token,
            submitted_token
        )
    ):
        abort(400)

    try:

        product = get_product_by_id(product_id)

        if product is None:
            abort(404)

        wishlist = session.get("wishlist", [])

        product_key = str(product_id)

        if product_key in wishlist:

            wishlist.remove(product_key)

            flash(
                "Product removed from wishlist.",
                "info"
            )

        else:

            wishlist.append(product_key)

            flash(
                f"{product['name']} added to wishlist.",
                "success"
            )

        session["wishlist"] = wishlist
        session.modified = True

    except Error:

        app.logger.exception(
            "Wishlist update failed"
        )

        flash(
            "Unable to update wishlist.",
            "danger"
        )

    return redirect(
        request.referrer or url_for("products")
    )


# ==================================================
# VIEW WISHLIST
# ==================================================

@app.route("/wishlist")
def view_wishlist():

    if not session.get("id"):

        flash(
            "Login to view your wishlist.",
            "info"
        )

        return redirect(url_for("login"))

    wishlist_items = []

    try:

        for product_key in session.get(
            "wishlist",
            []
        ):

            product = get_product_by_id(
                int(product_key)
            )

            if product:
                wishlist_items.append(product)

    except (Error, ValueError, TypeError):

        app.logger.exception(
            "Could not load wishlist"
        )

        flash(
            "Unable to load wishlist.",
            "danger"
        )

        return redirect(url_for("home"))

    return render_template(
        "user/wishlist.html",
        wishlist_items=wishlist_items
    )


# ==================================================
# REORDER PREVIOUS ORDER
# ==================================================

@app.route("/orders/<int:order_id>/reorder", methods=["POST"])
def reorder_order(order_id):

    user_id = session.get("id")

    if not user_id:
        flash("Please login to reorder.", "info")
        return redirect(url_for("login"))

    # CSRF token validation
    expected_token = session.get("cart_token")
    submitted_token = request.form.get("cart_token", "")

    if (
        not isinstance(expected_token, str)
        or not isinstance(submitted_token, str)
        or not expected_token
        or not submitted_token
        or not secrets.compare_digest(expected_token, submitted_token)
    ):
        abort(400)

    try:
        # Get products from the previous order
        order_items = get_order_items_for_reorder(
            order_id,
            user_id
        )

        if not order_items:
            flash(
                "This order is unavailable for reorder.",
                "warning"
            )
            return redirect(url_for("order_history"))

        current_cart = session.get("cart", {})

        if not isinstance(current_cart, dict):
            current_cart = {}

        # Create a clean copy of the existing cart
        updated_cart = {}

        for key, value in current_cart.items():
            try:
                product_id = int(key)
                quantity = int(value)
            except (TypeError, ValueError):
                continue

            if product_id > 0 and quantity > 0:
                updated_cart[str(product_id)] = quantity

        # Validate old-order products
        for item in order_items:

            product_id = int(item["product_id"])
            old_quantity = int(item["quantity"] or 0)

            if old_quantity <= 0:
                continue

            product = get_product_by_id(product_id)

            if not product:
                raise ValueError(
                    "One or more products are no longer available."
                )

            try:
                stock = int(product.get("quantity") or 0)
                current_price = Decimal(
                    str(product.get("price"))
                )
            except (TypeError, ValueError, ArithmeticError):
                raise ValueError(
                    f"Invalid price or stock for {product['name']}."
                )

            if current_price <= 0:
                raise ValueError(
                    f"Price unavailable for {product['name']}."
                )

            key = str(product_id)

            new_quantity = (
                updated_cart.get(key, 0) + old_quantity
            )

            if stock <= 0 or new_quantity > stock:
                raise ValueError(
                    f"Insufficient stock for {product['name']}. "
                    f"Available stock: {stock}."
                )

            updated_cart[key] = new_quantity

        if not updated_cart:
            flash(
                "No available products to reorder.",
                "warning"
            )
            return redirect(url_for("order_history"))

        # Update cart
        session["cart"] = updated_cart
        session.modified = True

        flash(
            "Previous order products added to your cart. "
            "Current prices will apply at checkout.",
            "success"
        )

        return redirect(url_for("view_cart"))

    except (Error, ValueError, TypeError, ArithmeticError):

        app.logger.exception(
            "Reorder failed for order %s",
            order_id
        )

        flash(
            "Unable to reorder. Please check product availability.",
            "warning"
        )

        return redirect(url_for("order_history"))


# ==================================================
# DELETE ORDER FROM HISTORY (SOFT HIDE)
# ==================================================


@app.route("/orders/<int:order_id>/hide", methods=["POST"])
def hide_order(order_id):

    user_id = session.get("id")

    if not user_id:
        return redirect(url_for("login"))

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

    try:
        hidden = hide_customer_order(order_id, user_id)

        if hidden:
            flash(
                "Order successfully removed from My Orders.",
                "success"
            )
        else:
            flash(
                "Order not found or already removed.",
                "warning"
            )

    except Error:
        app.logger.exception("Order history deletion failed")
        flash("Unable to remove order.", "danger")

    return redirect(url_for("order_history"))



# ==================================================
# LOGOUT
# ==================================================

@app.route("/logout")
def logout():

    session.clear()

    flash(
        "You have been logged out successfully.",
        "success"
    )

    return redirect(url_for("home"))


# ==================================================
# RUN APPLICATION
# ==================================================

if __name__ == "__main__":

    try:

        print(createTables())

        app.run(
            host="127.0.0.1",
            port=5000,
            debug=True,
            use_reloader=False
        )

    except Error:

        app.logger.exception(
            "Database initialization failed"
        )

        print(
            "Unable to initialize the database. "
            "Please check your MySQL connection."
        )
