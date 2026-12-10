from datetime import datetime

from core.timeutil import utc_now


def test_utc_now_returns_second_precision_z_timestamp():
    value = utc_now()

    assert value.endswith("Z")
    assert datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    ) == value
