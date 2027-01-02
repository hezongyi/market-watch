"""On-demand validation maintenance. Never delete a report or an OMS record."""

import shutil
import tempfile

from sqlalchemy import func, select

from ..trading.domain import fail
from ..trading.models import Validation

DAY = 86400000
INPUT_TTL = 7 * DAY
TRACE_TTL = 30 * DAY
MIN_FREE = 512 * 1024**2
MAX_INPUTS = 128
MAX_TRACES = 256


def admit(db, now):
    if shutil.disk_usage(tempfile.gettempdir()).free < MIN_FREE:
        fail("LIMIT", "模拟临时空间不足，已暂停新验证")
    for age, limit in ((INPUT_TTL, MAX_INPUTS), (TRACE_TTL, MAX_TRACES)):
        count = db.scalar(
            select(func.count()).select_from(Validation).where(Validation.created_at > now - age)
        )
        if count >= limit:
            fail("LIMIT", "验证存储已满，已保留既有报告")


def collect(db, now):
    # Bounded transactions. Expired inputs cannot be replayed even before
    # the next submission reclaims the corresponding storage.
    table = Validation
    for age, flag in ((INPUT_TTL, "input_expired"), (TRACE_TTL, "trace_expired")):
        rows = db.scalars(
            select(table)
            .where(
                table.status.in_(["completed", "failed"]),
                table.created_at <= now - age,
                table.report[flag].as_boolean().is_(None),
            )
            .order_by(table.created_at)
            .limit(8)
            .with_for_update(skip_locked=True)
        )
        for row in rows:
            report = {**row.report, flag: True}
            if flag == "input_expired":
                row.frozen = {}
            else:
                report["cases"] = [{**c, "evidence": []} for c in report.get("cases", [])]
            row.report = report
        db.flush()
