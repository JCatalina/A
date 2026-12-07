"""
Root entrypoint for cloud hosting platforms (e.g., Wispbyte / Pterodactyl)
that expect a top-level `main.py` startup file.
"""
import os
import sys

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")

# Add backend/ to sys.path and switch working directory for bare imports
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)
os.chdir(BACKEND_DIR)

if __name__ == "__main__":
    import uvicorn
    from app import app

    host = os.environ.get("APP_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("APP_PORT") or os.environ.get("SERVER_PORT") or os.environ.get("PORT") or 8000)
    uvicorn.run(app, host=host, port=port, reload=False)

