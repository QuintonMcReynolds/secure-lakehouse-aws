"""Checks Java before Spark starts, because Spark's own failure is a wall of stack trace."""

import os
import re
import shutil
import subprocess

HELP = """This needs Java 17 ({found}).

macOS:   brew install openjdk@17
         export JAVA_HOME="$(brew --prefix openjdk@17)/libexec/openjdk.jdk/Contents/Home"
Ubuntu:  sudo apt install openjdk-17-jre-headless
Other:   https://adoptium.net, then set JAVA_HOME to the install folder"""


def parse_major(version_output: str) -> int | None:
    """'17.0.9' -> 17, '25' -> 25, and the old style '1.8.0_392' -> 8."""
    match = re.search(r'version "(?:1\.)?(\d+)', version_output)
    return int(match.group(1)) if match else None


def installed_java() -> int | None:
    home = os.environ.get("JAVA_HOME")
    java = os.path.join(home, "bin", "java") if home else shutil.which("java")
    if not java:
        return None
    try:
        done = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=60)
    except OSError:
        return None
    return parse_major(done.stderr + done.stdout)


def require_java() -> None:
    major = installed_java()
    if major is None:
        raise SystemExit(HELP.format(found="none was found"))
    # Java 24 removed the Security Manager, which the Hadoop code inside Spark 3.5 still calls.
    if major >= 24:
        raise SystemExit(HELP.format(found=f"found Java {major}, which Spark 3.5 can't run on"))
