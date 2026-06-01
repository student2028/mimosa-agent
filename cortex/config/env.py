import os
from pathlib import Path

def get_real_home() -> Path:
    """Get the true user home directory even if HOME is overridden by an agent runner.
    Respects pytest mock environments when PYTEST_CURRENT_TEST is present.
    """
    if "PYTEST_CURRENT_TEST" in os.environ:
        return Path.home()

    if os.name == "posix":
        try:
            import pwd
            return Path(pwd.getpwuid(os.getuid()).pw_dir)
        except Exception:
            pass
    return Path.home()
