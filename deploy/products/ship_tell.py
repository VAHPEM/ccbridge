"""What the phone hears of a product that follows main: Alertmanager gets an alert while something is bad, and its end."""
import datetime
import json
import os
import sys
import urllib.request

from cluster import NOT_STARTED
from ship_base import ALERT_HOURS, now, write_note

ALERTS = os.environ.get("PRODUCTS_ALERTS") or "http://127.0.0.1:9093"


def failing(note):
    """The commit to ring about. What may pass by itself rings only when it failed twice: after a boot much is not there yet."""
    return note["commit"] or "unknown" if note["lasting"] or note["tries"] > 1 else None


def tell(name, note, bad, follows, keep=True):
    """Alertmanager gets the alert while the product is bad (again each minute, the phone rings once), and its end after the repair.

    Only for a product that follows main: for another one a person sits at the terminal, and nobody would end the alert."""
    before = note.get("alert")
    if not follows or not (bad or before):
        return
    alerts, end = [], now()
    failed_at = note.get("at") or end.timestamp()              # none: not even a file could be written
    begun = note.get("alert_since") or failed_at               # the same as last time, as long as it is the same alert
    since = begun if before == bad else failed_at
    if before and before != bad:
        alerts.append(alert(name, before, "%s: this failure is over" % name, "", begun, end))
    if bad:
        alerts.append(alert(name, bad, *words(name, note, bad), since, end + datetime.timedelta(hours=ALERT_HOURS)))
    asked = urllib.request.Request(ALERTS.rstrip("/") + "/api/v2/alerts", data=json.dumps(alerts).encode("utf-8"),
                                   headers={"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked, timeout=10):
            pass
    except (OSError, ValueError) as error:         # the note still has the old alert, so the next minute tries again
        print("products: %s: Alertmanager was not told: %s" % (name, error), file=sys.stderr)
        return
    if keep and (before != bad or note.get("alert_since") != since):
        note.update(alert=bad, alert_since=since if bad else None)
        write_note(name, note)


def words(name, note, bad):
    """(summary, description) of the alert: product, commit, step and next command, never the output of a build."""
    commit = bad[:12]
    if note.get("step") != "deploy":
        runs = "The product was not well before that either: products.sh status %s." % name if note.get("live") in ("down", "wrong", "other", "changed") else \
            "The version that runs was not touched."
        return ("%s: ship stopped at step %s" % (name, note["step"]),
                "Commit %s: %s. %s Next: merge a repair, or `products.sh ship %s --again`; the whole output: "
                "journalctl --user -u products-ship" % (commit, note["why"], runs, name))
    said, next_ = {
        "back": ("the new version went back by itself", "The version before runs again. Next: merge a repair"),
        "wrong": ("went back, but the old version fails its check too: it needs you",
                  "Next: `kubectl -n %s logs check`, then merge a repair, or bring the copy back" % name),
        "down": ("DOWN, it needs you", "Next: `products.sh status %s`, then merge a repair, or `products.sh back %s`" % (name, name)),
        "changed": ("Flux has it, but a volume or the password is not the same as before: it needs you",
                    "Main does not come. Next: the same `products.sh follow %s ...` again names the way back" % name),
        "refused": ("Flux did not take the new version", "The version that runs was not touched. Next: `products.sh status %s`" % name),
    }.get(note.get("live"), ("nobody knows whether the new version runs", "Next: `products.sh status %s`" % name))
    if (note.get("live"), note["why"]) == ("back", NOT_STARTED):
        said, next_ = "the new version was not started", "The version before runs on. Next: products.sh dump %s shows why no copy could be made" % name
    return "%s: %s" % (name, said), "Commit %s: %s. %s." % (commit, note["why"], next_)


def alert(name, commit, summary, description, since, end):
    """since: always said, or Alertmanager takes the end for the start, and that is hours ahead."""
    start = min(datetime.datetime.fromtimestamp(since, datetime.timezone.utc), now())
    return {"labels": {"alertname": "ProductShip", "severity": "critical", "product": name, "commit": commit[:12]},     # who it is: never changes
            "annotations": {"summary": summary, "description": description},
            "startsAt": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "endsAt": end.strftime("%Y-%m-%dT%H:%M:%SZ")}
