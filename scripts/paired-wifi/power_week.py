"""Validated local-time awake intervals for the existing host power policy."""
from datetime import datetime, time, timedelta
import re


def _minute(text, *, end=False):
    if end and text == '24:00':
        return 1440
    if not isinstance(text, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', text):
        raise ValueError('invalid local time')
    return int(text[:2]) * 60 + int(text[3:])


def parse_week(raw):
    """ISO weekday keys, sorted half-open ranges. Never infer a missing day."""
    days = tuple(str(i) for i in range(1, 8))
    if not isinstance(raw, dict) or set(raw) != set(days):
        raise ValueError('all seven days are required')
    week = []
    for key in days:
        slots = []
        if not isinstance(raw[key], list):
            raise ValueError('invalid day')
        for pair in raw[key]:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError('invalid awake range')
            start, stop = _minute(pair[0]), _minute(pair[1], end=True)
            if start >= stop or (slots and start < slots[-1][1]):
                raise ValueError('empty, unsorted or overlapping awake ranges')
            if slots and start == slots[-1][1]:
                start = slots.pop()[0]
            slots.append((start, stop))
        week.append(tuple(slots))
    if not any(week):
        raise ValueError('a wake time is required')
    return tuple(week)


def sleep_window(week, timestamp):
    """Return a stable start ID and next wake for one continuous gap in the week."""
    local = datetime.fromtimestamp(timestamp)
    today = local.weekday()
    minute = local.hour * 60 + local.minute
    if any(start <= minute < stop for start, stop in week[today]):
        return None

    # Use local calendar days, including midnight at the end of a full day.
    # Adjacent days may both be asleep, or both completely awake.
    midnight = datetime.combine(local.date(), time.min)
    previous = following = None
    for offset in range(8):
        if previous is None:
            for _, stop in reversed(week[(today - offset) % 7]):
                if offset or stop <= minute:
                    previous = midnight + timedelta(days=-offset, minutes=stop)
                    break
        if following is None:
            for start, _ in week[(today + offset) % 7]:
                if offset or start > minute:
                    following = midnight + timedelta(days=offset, minutes=start)
                    break
        if previous is not None and following is not None:
            return previous.isoformat(timespec='minutes'), following.timestamp()
    raise ValueError('no wake time')


def describe_week(week):
    def clock(m):
        return f'{m // 60:02d}:{m % 60:02d}'

    parts = []
    names = '一二三四五六日'
    i = 0
    while i < 7:
        j = i + 1
        while j < 7 and week[i] == week[j]:
            j += 1
        label = '周' + names[i]
        if j > i + 1:
            label += '至周' + names[j - 1]
        if not week[i]:
            hours = '全天休眠'
        elif week[i] == ((0, 1440),):
            hours = '全天唤醒'
        else:
            hours = '、'.join(f'{clock(a)}–{clock(b)}' for a, b in week[i])
        parts.append(label + ' ' + hours)
        i = j
    return '唤醒时段为' + '。'.join(parts) + '。其余时间休眠'
