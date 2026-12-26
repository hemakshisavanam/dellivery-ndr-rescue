import os
from flask import Flask, render_template
from config import Config
from extensions import csrf, db, login_manager, migrate
from models import User
from routes.auth import auth_bp
from routes.main import main_bp
from routes.api import api_bp


def create_app(config_class=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Respect Render / reverse-proxy TLS headers in production
    if os.environ.get("FLASK_ENV") == "production":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(api_bp)

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404, title="Page Not Found", message="The requested shipment or page does not exist."), 404

    @app.errorhandler(500)
    def server_error(_e):
        return render_template("error.html", code=500, title="Internal Server Error", message="Something went wrong safely. Please try again."), 500

    with app.app_context():
        db.create_all()
        _ensure_default_accounts(app)

    return app


def _ensure_default_accounts(app: Flask) -> None:
    if app.config.get("TESTING"):
        return
    admin_email = app.config.get("DEFAULT_ADMIN_EMAIL", "ops@dellivery.local").lower()
    if not User.query.filter_by(email=admin_email).first():
        admin = User(name="Ritu Malhotra", email=admin_email, role="admin")
        admin.set_password(app.config.get("DEFAULT_ADMIN_PASSWORD", "ChangeMe123!"))
        db.session.add(admin)

    agent_email = os.environ.get("DEFAULT_AGENT_EMAIL", "agent@dellivery.local").lower()
    if not User.query.filter_by(email=agent_email).first():
        agent = User(name="Fatima Khan", email=agent_email, role="agent")
        agent.set_password(os.environ.get("DEFAULT_AGENT_PASSWORD", "Agent123!"))
        db.session.add(agent)

    # Idempotent Evaluator / Demo account provisioning (ONLY when both env vars are set; never overwrites existing password)
    eval_email = (app.config.get("DEMO_EVALUATOR_EMAIL") or "").strip().lower()
    eval_pw = app.config.get("DEMO_EVALUATOR_PASSWORD") or ""
    if eval_email and eval_pw and not User.query.filter_by(email=eval_email).first():
        evaluator = User(name="Project Evaluator (Demo)", email=eval_email, role="evaluator", is_active_user=True)
        evaluator.set_password(eval_pw)
        db.session.add(evaluator)

    # Seed persistent AgentRegistry catalog idempotently
    from models import AgentRegistry
    from services.agents.registry import AGENT_CATALOG
    for meta in AGENT_CATALOG:
        if not AgentRegistry.query.filter_by(agent_key=meta["name"]).first():
            db.session.add(
                AgentRegistry(
                    agent_key=meta["name"],
                    display_name=meta["display_name"],
                    category=meta["category"],
                    responsibility=meta["responsibility"],
                    is_enabled=True,
                )
            )

    db.session.commit()


if __name__ == "__main__":
    app = create_app()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_ENV") != "production")
