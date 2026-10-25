"""ASGI entrypoint: ``uvicorn procurement.api.main:app``."""

from procurement.api.app import create_app

app = create_app()
