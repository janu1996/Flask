import secrets
from flask import (
    Blueprint,abort,flash,g,redirect,render_template,
    request,session,url_for
)
from mysql.connector import IntegrityError,errorcode
from database.connection import DatabaseConnection
admin = Blueprint("admin",__name__,url_prefix="/admin")
@admin.before_request
def require_admin():
    user_id = session.get("id")
    if not user_id:
        return redirect(url_for("login"))
    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:
            cursor.execute(
                """SELECT USERID as id,USERNAME as Name,
                EMAIL as email,PHONE as phone
                from users where userid = %s
                AND role = "ADMIN" AND IS_ACTIVE = TRUE
                AND IS_VERIFIED = TRUE""",(user_id,),
            )
            #here g is Flask's place to store temp data 
            #for the current request.
            g.admin_user = cursor.fetchone() #admin record
        if g.admin_user is None:
            abort(403)
        if request.method == "POST":
            #csrf -> cross site request forgery 
            expected = session.get("admin_csrf","")
            submitted = request.form.get("csrf_token","")
            if not expected or not secrets.compare_digest(
                expected.encode("utf-8"),submitted.encode("utf-8")
            ):
                abort(400,
                      description ="Reload the dashboard and try again")

        
        
@admin.get("/")
def dashboard():
    if "admin_csrf" not in session:
        session["admin_csrf"] = secrets.token_urlsafe(32)
    with DatabaseConnection() as connection:
        with connection.cursor(dictionary=True) as cursor:
            cursor.execute(
            "SELECT NAME as name from categories order by name")
    return render_template(
        "admin/dashboard.html",profile = g.admin_user,
        csrf_token = session["admin_csrf"],
        categories=categories,)  