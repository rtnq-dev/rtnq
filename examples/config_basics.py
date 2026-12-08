"""Load a profile and explicit environment overrides without recording secrets."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import App


def main():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "rtnq.toml"
        path.write_text("""
[settings]
debug = true
port = 8000
[profiles.production]
debug = false
[env]
port = "STORE_PORT"
[secrets]
api_token = "STORE_TOKEN"
""", encoding="utf-8")
        app = App("Store")
        app.config.load(path, profile="production",
                        environ={"STORE_PORT": "9000", "STORE_TOKEN": "demo-only"})
        print("PROFILE:", app.config.profile)
        print("DEBUG:", app.config.debug)
        print("PORT:", app.config.port)
        print("SECRET IN EXPORT:", "api_token" in app.config.to_dict())
        print("TIMELINE REVISION:", app.timeline.revision)
        assert app.config.secret("api_token") == "demo-only"


if __name__ == "__main__":
    main()
