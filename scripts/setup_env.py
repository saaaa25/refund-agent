"""Create .env from .env.example, giving every empty password and token a random value.

Existing values are kept, so this is safe to run every time.
Usage: python3 scripts/setup_env.py [folder]
"""

import os
import secrets
import sys
from pathlib import Path

# Written to .env without a value, for the user to fill in.
FILLED_IN_BY_HAND = {"MODEL_PROVIDER", "MODEL_NAME", "ANTHROPIC_API_KEY"}

folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent
env_file = folder / ".env"


def names_with_values(text: str) -> dict[str, str]:
    lines = [line for line in text.splitlines() if "=" in line and not line.startswith("#")]
    return dict(line.split("=", 1) for line in lines)


existing = env_file.read_text() if env_file.exists() else ""
present = names_with_values(existing)
added = [name for name in names_with_values((folder / ".env.example").read_text()) if name not in present]

if added:
    if existing and not existing.endswith("\n"):
        existing += "\n"
    generated = [name for name in added if name not in FILLED_IN_BY_HAND]
    content = existing
    for name in added:
        content += f"{name}={secrets.token_hex(24) if name in generated else ''}\n"
    # Create the file unreadable to other users before any secret is written to it.
    fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(content)
    if generated:
        print(f"Generated in {env_file}: {', '.join(generated)}")
