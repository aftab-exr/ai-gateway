"""Generate private local secrets once; never overwrite existing credentials."""
import base64
import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]
path = root / ".env.local"
try:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
except FileExistsError:
    print(".env.local already exists; preserving your credentials.")
else:
    with os.fdopen(fd, "w") as out:
        out.write(f"ADMIN_TOKEN={secrets.token_urlsafe(32)}\n")
        out.write(f"BYOK_ENCRYPTION_KEY={base64.urlsafe_b64encode(os.urandom(32)).decode()}\n")
    print("Created .env.local. Open locally to find your ADMIN_TOKEN.")
print("Start: docker compose -f compose.local.yml up -d --build")
print("Open http://localhost:8000")
