from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from extensions import db
from models import User, AuditLog

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        user = User.query.filter_by(email=email).first()
        if user and not user.is_active:
            db.session.add(AuditLog(user_id=user.id, action="login_blocked_inactive", entity_type="user", entity_id=str(user.id), ip_address=request.remote_addr))
            db.session.commit()
            flash("This account has been deactivated. Contact your administrator.", "danger")
            return render_template("login.html")
        if user and user.check_password(password) and user.is_active:
            login_user(user, remember=bool(request.form.get("remember")))
            db.session.add(AuditLog(user_id=user.id, action="login", entity_type="user", entity_id=str(user.id), ip_address=request.remote_addr))
            db.session.commit()
            next_url = request.args.get("next")
            if next_url and next_url.startswith("/"):
                return redirect(next_url)
            if user.has_role("admin"):
                return redirect(url_for("main.admin_control"))
            if user.has_role("ops_lead"):
                return redirect(url_for("main.assignments_page"))
            if user.role == "viewer":
                return redirect(url_for("main.analytics"))
            return redirect(url_for("main.my_deliveries"))
        db.session.add(AuditLog(action="login_failed", entity_type="user", entity_id=email[:64], ip_address=request.remote_addr))
        db.session.commit()
        flash("Invalid email or password.", "danger")

    return render_template("login.html")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or password
        requested_role = (request.form.get("role") or "agent").strip().lower()
        # Public self-registration MUST NOT allow privileged roles (admin / ops_lead)
        allowed_self_roles = {"agent", "viewer"}
        role = requested_role if requested_role in allowed_self_roles else "agent"

        if not name or not email or len(password) < 6:
            flash("Please provide a valid name, email, and password (min 6 characters).", "danger")
            return render_template("register.html")

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html")

        if User.query.filter_by(email=email).first():
            flash("An account with that email already exists.", "warning")
            return render_template("register.html")

        user = User(name=name, email=email, role=role)
        user.set_password(password)
        db.session.add(user)
        db.session.add(AuditLog(action="register", entity_type="user", entity_id=email, details_masked=f"role={role}", ip_address=request.remote_addr))
        db.session.commit()
        login_user(user)
        flash("Welcome to Dellivery NDR Rescue!", "success")
        return redirect(url_for("main.dashboard"))

    return render_template("register.html")


@auth_bp.route("/logout", methods=["POST", "GET"])
@login_required
def logout():
    db.session.add(AuditLog(user_id=current_user.id, action="logout", entity_type="user", entity_id=str(current_user.id), ip_address=request.remote_addr))
    db.session.commit()
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("main.index"))
