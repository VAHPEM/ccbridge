"""Read-only check of Terminal's profiles named "ccbridge" (`ccbridge doctor`'s "Terminal profile" row).

Terminal compares an opened .terminal only with the profile of the same name, so a stale or edited "ccbridge"
makes every window add "ccbridge <n>". ccbridge only reads (`defaults export`, no Apple Events, no permission)
and never writes Terminal's preferences."""
import plistlib
import re
import subprocess

from .winstart import PROFILE, settings

MATTERS = ("CommandString", "RunCommandAsShell", "shellExitAction")
COPY = re.compile(r"^" + re.escape(PROFILE) + r" \d+$")


def profile_drift(run=None):
    """Terminal's profiles named ccbridge, read-only (`defaults export`, no Apple Events): (level, detail).
    Terminal compares an opened .terminal only with the profile of the same name, so a stale or edited
    "ccbridge" makes every window add "ccbridge <n>". Never writes Terminal's preferences."""
    try:
        p = (run or subprocess.run)(["defaults", "export", "com.apple.Terminal", "-"], capture_output=True, timeout=20)
        if p.returncode != 0:
            return "INFO", "could not look at Terminal's profiles (defaults exit %s)" % p.returncode
        profiles = plistlib.loads(p.stdout).get("Window Settings", {})
        if not isinstance(profiles, dict):
            raise ValueError("Window Settings is not a dictionary")
        want = plistlib.loads(settings())
        names = [n for n in profiles if isinstance(n, str) and (n == PROFILE or COPY.match(n))]
    except Exception as e:  # a failed or odd read is "could not look", never OK, never an exception
        return "INFO", "could not look at Terminal's profiles (%s)" % (str(e) or type(e).__name__)
    bad = sorted((n for n in names if COPY.match(n)), key=lambda n: int(n.rsplit(" ", 1)[1]))
    cur = profiles.get(PROFILE)
    if cur is not None and not (isinstance(cur, dict) and all(cur.get(k) == want[k] for k in MATTERS)):
        bad.insert(0, PROFILE)
    if not bad:
        return "OK", ("no stale Terminal profile" if not names else "one clean Terminal profile '%s'" % PROFILE)
    return "WARN", ("Terminal profiles to delete: %s (Terminal > Settings > Profiles, select it, press \u2212). "
                    "The next ccbridge window then recreates one clean '%s'. ccbridge never edits Terminal's "
                    "preferences." % (", ".join("'%s'" % n for n in bad), PROFILE))
