"""Order endpoints."""
from flask import Blueprint, jsonify

from .db import fetch_user

bp = Blueprint("orders", __name__)


@bp.get("/users/<int:user_id>")
def get_user(user_id):
    user = fetch_user(user_id)
    if user is None:
        return jsonify(error="not found"), 404
    return jsonify(id=user[0], name=user[1])
