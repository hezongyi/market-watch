"""Mobile presentation only. Execution calendars and UTC evidence stay unchanged."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, field_validator

from .storage import Preference, instant

DEFAULT_ZONE = "Asia/Shanghai"
KEY = "mobile_display"


class MobileDisplay(BaseModel):
    timezone: str = DEFAULT_ZONE

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("未知时区") from None
        return value


def read_display(db):
    row = db.get(Preference, KEY)
    return MobileDisplay.model_validate(row.value if row else {}).model_dump()


def save_display(db, body):
    row = db.get(Preference, KEY)
    if row:
        row.value = body.model_dump()
    else:
        db.add(Preference(key=KEY, value=body.model_dump()))
    return body.model_dump()


def event_time(stamp, zone):
    value = instant(stamp).astimezone(ZoneInfo(zone))
    offset = value.strftime("%z")
    label = "UTC" if offset == "+0000" else f"UTC{offset[:3]}:{offset[3:]}"
    return f"{value:%Y-%m-%d %H:%M:%S} {label}"


def delivery_message(message, stamp, zone):
    """Replace only our generated line, never custom text or stored evidence."""
    lines = message.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith("发生时间 "):
            _, separator, suffix = lines[index].partition(" / 检测延迟 ")
            lines[index] = "发生时间 " + event_time(stamp, zone) + (separator + suffix if separator else "")
            break
    return "\n".join(lines)
