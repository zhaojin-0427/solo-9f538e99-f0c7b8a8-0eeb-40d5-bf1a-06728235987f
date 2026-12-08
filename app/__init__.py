import os

from flask import Flask

from .db import init_app


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.update(
        DATABASE=os.environ.get("WINDCHIME_DB", os.path.join(app.instance_path, "windchime.sqlite3")),
        SECRET_KEY=os.environ.get("WINDCHIME_SECRET", "dev-only-secret"),
    )
    if test_config:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    init_app(app)

    from .routes import bp

    app.register_blueprint(bp)
    return app
