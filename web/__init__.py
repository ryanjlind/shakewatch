"""ShakeWatch web app: a CesiumJS globe over the USGS event tables."""

from __future__ import annotations

from dotenv import load_dotenv
from flask import Flask

from web.routes import bp


def create_app() -> Flask:
    load_dotenv()
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.register_blueprint(bp)
    return app
