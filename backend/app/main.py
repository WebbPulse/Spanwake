"""Root A: every domain on one application, for the test suite and a local uvicorn."""

from app.wiring import build_app

app = build_app()
