"""WSGI entry point for gunicorn / production serving."""
from app import create_app

app = create_app()
