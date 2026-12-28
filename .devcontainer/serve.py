"""Start the Codespaces preview with credentials private to its owner."""

import json
import os
import secrets
import sys
from pathlib import Path


def main():
    state = Path(sys.argv[1])
    credential_path = state / "credentials.json"
    variables = ("FDE_CENTRAL_TOKEN", "FDE_WEST_TOKEN", "FDE_OPERATIONS_TOKEN")
    if not credential_path.exists():
        tokens = {variable: secrets.token_urlsafe(32) for variable in variables}
        try:
            with credential_path.open("x") as file:
                json.dump(tokens, file, indent=2)
        except FileExistsError:
            pass
    credentials = json.loads(credential_path.read_text())
    for variable in variables:
        os.environ.setdefault(variable, credentials[variable])
    name = os.environ["CODESPACE_NAME"]
    domain = os.environ["GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN"]
    os.environ["FDE_HTTPS_ORIGIN"] = f"https://{name}-8765.{domain}"
    app = Path(__file__).resolve().parent.parent / "app.py"
    os.execv(sys.executable, [
        sys.executable, str(app), "--host", "0.0.0.0", "--database", str(state / "warehouse.sqlite3"),
    ])


if __name__ == "__main__":
    main()
