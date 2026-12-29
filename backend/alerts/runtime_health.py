"""Progress written by actual runtime loops, with fenced per-role records."""

import logging
import threading
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from . import build_info
from .config import settings
from .storage import Preference, now_ms, transaction

log = logging.getLogger(__name__)
CURRENT = ContextVar("runtime_progress", default=None)
WRITE_MS = 5000
STALE_MS = 15000
STARTUP_MS = 60000
# A deploy starts a role once or twice; the third start inside one window is a loop.
RESTART_WINDOW_MS = 300_000
RESTART_LIMIT = 3
MAINTENANCE_PREFIX = "runtime_maintenance:"
MARKET_ROLES = ("pricing", "realtime", "composite_aggregate", "alert_indicator",
                "chart_alert", "switch_activation", "market_ownership")
NOTIFICATION_ROLES = (
    "notification_projection", "notification_retention", "notification_delivery",
    "notification_ownership", "notification_health",
)


def data_roles():
    from .provider_capabilities import enabled_sources
    from .provider_transport import ORIGINS

    providers = tuple(role for source in enabled_sources(history=True)
                      for role in (f"provider_live_{source}", f"provider_warm_{source}")
                      if not role.startswith("provider_live_") or source in enabled_sources())
    transports = tuple(f"provider_transport_{source}" for source in ORIGINS)
    return providers + transports + ("provider_janitor", "catalog_runtime", "chart_history",
                        "history_network", "history_compute", "native_history", "chart_aggregation",
                        "market_stream", "switch_shadow", "retention", "data_ownership")


TRADING_ROLES = ("trading_management", "mt4_continuation") + (("oms_compute",) if settings.oms_compute_pairs or settings.oms_demo_baselines else ())


def trading_roles():
    return TRADING_ROLES if settings.trading_runtime_enabled else ()


def expected_roles():
    """Roles the deployment configuration starts; a live heartbeat never adds one.

    The independent alert profile reuses MARKET_ROLES' chart_alert slot, so its
    deployment keeps ALERTS_MARKET_RUNTIME_CHART_ALERT_ENABLED enabled here too.
    The weekly activation loop follows its own switch: switching it off is a
    configuration choice, not a missing role.
    """
    market = tuple(role for role in MARKET_ROLES
                   if role != "market_ownership"
                   and (role != "chart_alert" or settings.market_runtime_chart_alert_enabled)
                   and (role != "switch_activation" or settings.switch_auto_activate_enabled))
    return (tuple(f"market:{role}" for role in market)
            + tuple(f"data:{role}" for role in data_roles() if role != "data_ownership")
            + tuple(f"notifications:{role}" for role in NOTIFICATION_ROLES)
            + (("notifications:oms_inspection",) if settings.trading_runtime_enabled else ())
            + tuple(f"trading:{role}" for role in trading_roles()))


def key(role):
    return f"worker_health:runtime:{settings.runtime_deployment}:{role}"


def restarts(db, *, at=None):
    """Groups and roles reaching RESTART_LIMIT starts inside one restart window."""
    stamp = now_ms() if at is None else at
    prefix = key("")
    hot = []
    for row in db.scalars(select(Preference).where(
            Preference.key.startswith(prefix, autoescape=True))).all():
        starts = [value for value in row.value.get("starts", [])
                  if value and value > stamp - RESTART_WINDOW_MS]
        if len(starts) >= RESTART_LIMIT:
            hot.append((row.value.get("group", "runtime"),
                        row.value.get("role") or row.key.removeprefix(prefix), len(starts)))
    return hot


def maintenance_key():
    return MAINTENANCE_PREFIX + settings.runtime_deployment


def maintenance(db, *, at=None):
    """The bounded planned-maintenance window for this deployment, while it is open."""
    stamp = now_ms() if at is None else at
    row = db.get(Preference, maintenance_key())
    window = row.value if row else {}
    return window if window.get("until", 0) > stamp else None


def paused(window, group):
    """Whether a maintenance window pauses expectation checks for one group."""
    if not window:
        return False
    groups = window.get("groups") or ()
    return not groups or group in groups


def maintain(db, *, minutes, groups=(), note="", at=None):
    """Record an explicit maintenance window; it ends by itself at its until time."""
    stamp = now_ms() if at is None else at
    window = {"until": stamp + minutes * 60_000, "started_at": stamp,
              "groups": list(groups), "note": note}
    row = db.get(Preference, maintenance_key())
    if row:
        row.value = window
    else:
        db.add(Preference(key=maintenance_key(), value=window))
    return window


def clear_maintenance(db):
    row = db.get(Preference, maintenance_key())
    if row:
        db.delete(row)


class Progress:
    """A boot owns its record until the next owner replaces it under a group lock.

    Updates lock and compare the stored boot ID in the same transaction. A late
    completion from a former boot cannot overwrite the replacement's record.
    This fences health writes; task publication still uses its existing leases.
    """

    def __init__(self, group, role, boot_id, *, deadline_ms=STALE_MS):
        self.group, self.role, self.boot_id = group, role, boot_id
        self.background = (group == "data" and not role.endswith("ownership")) or (
            group == "notifications" and role in (
                "notification_projection", "notification_retention", "notification_delivery"))
        self.write_ms = 30000 if self.background else WRITE_MS
        self.deadline_ms = max(deadline_ms, 90000) if self.background else deadline_ms
        self.saved_at, self.saved_signature = None, None
        self.lock = threading.Lock()

    def claim(self, session=None):
        stamp = now_ms()
        with transaction() if session is None else nullcontext(session) as db:
            insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
            db.execute(insert(Preference).values(key=key(self.role), value={})
                       .on_conflict_do_nothing(index_elements=["key"]))
            row = db.scalar(select(Preference).where(Preference.key == key(self.role)).with_for_update())
            previous = row.value
            starts = [at for at in previous.get("starts", [])
                      if at > stamp - RESTART_WINDOW_MS][-9:]
            row.value = dict(group=self.group, role=self.role,
                deployment=settings.runtime_deployment, boot_id=self.boot_id,
                started_at=stamp, starts=[*starts, stamp], state="starting",
                checked_at=None, last_success_at=None, error_type=None,
                stale_after_ms=self.deadline_ms, build=build_info.read())

    def record(self, *, state="idle", error=None, completed=True, watermark=None):
        stamp = now_ms()
        error_type = type(error).__name__ if isinstance(error, BaseException) else error
        healthy_state = "success" if self.background and state in ("idle", "running") else state
        signature = healthy_state, error_type, completed
        with self.lock:
            if (self.saved_at is not None and signature == self.saved_signature
                    and stamp - self.saved_at < self.write_ms):
                return
            with transaction() as db:
                row = db.scalar(select(Preference).where(
                    Preference.key == key(self.role)).with_for_update())
                if not row or row.value.get("boot_id") != self.boot_id:
                    return
                value = dict(row.value, state=state)
                # A retry beginning is neither a completed check nor recovery.
                if completed:
                    value["checked_at"] = stamp
                    if state == "waiting_input" and error_type is None:
                        error_type = row.value.get("error_type")
                    value["error_type"] = error_type
                    if not error_type:
                        value["last_success_at"] = stamp
                    if watermark is not None:
                        value["watermark"] = watermark
                elif error_type:
                    value["error_type"] = error_type
                row.value = value
            self.saved_at, self.saved_signature = stamp, signature


class RuntimeOwnershipLost(RuntimeError):
    """Raised when this loop's boot has been replaced by a new owner."""


def assert_current(db):
    """Fence a business transaction against a newer runtime boot."""
    reporter = CURRENT.get()
    if reporter is None:
        return
    row = db.scalar(select(Preference).where(
        Preference.key == key(reporter.role)).with_for_update())
    if not row or row.value.get("boot_id") != reporter.boot_id:
        raise RuntimeOwnershipLost(f"Runtime ownership lost for {reporter.role}")


def progress(*, state="idle", error=None, completed=True, watermark=None):
    reporter = CURRENT.get()
    if reporter is not None:
        try:
            reporter.record(state=state, error=error, completed=completed, watermark=watermark)
        except Exception as exc:
            # Leave the persisted timestamp unchanged when PG is unavailable.
            log.warning("runtime_progress_unavailable role=%s type=%s",
                        reporter.role, type(exc).__name__)


@contextmanager
def reporting(reporter):
    token = CURRENT.set(reporter)
    try:
        yield
    finally:
        CURRENT.reset(token)


def summary(db, roles=MARKET_ROLES, *, at=None):
    stamp = now_ms() if at is None else at
    result = []
    for role in roles:
        row = db.get(Preference, key(role))
        value = dict(row.value) if row else {"role": role, "state": "missing"}
        if row:
            checked = value.get("checked_at")
            if checked is None:
                if stamp - value["started_at"] >= STARTUP_MS:
                    value["state"] = "stale"
            elif stamp - checked >= value["stale_after_ms"]:
                value["state"] = "stale"
        result.append(value)
    return result


def boot():
    return str(uuid.uuid4())
