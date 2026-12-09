"""The deployment's settings, read from CDK context and checked before
anything is synthesised (see the deployment spec for the table).

    cdk deploy -c instanceType=m7g.large -c volumeThroughput=250
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Graviton (arm64) instance types with at least 8 GiB, and their memory.
# Lean needs about 2 GB for the default imports and 3.5 GB for all of
# Mathlib, besides the 4.3 GB of unpacked files in memory.
INSTANCE_MEMORY_GIB = {
    "t4g.large": 8,
    "t4g.xlarge": 16,
    "t4g.2xlarge": 32,
    "m6g.large": 8,
    "m6g.xlarge": 16,
    "m6g.2xlarge": 32,
    "m7g.large": 8,
    "m7g.xlarge": 16,
    "m7g.2xlarge": 32,
    "m7g.4xlarge": 64,
    "m8g.large": 8,
    "m8g.xlarge": 16,
    "m8g.2xlarge": 32,
    "m8g.4xlarge": 64,
    "c7g.xlarge": 8,
    "c7g.2xlarge": 16,
    "c7g.4xlarge": 32,
    "c8g.xlarge": 8,
    "c8g.2xlarge": 16,
    "c8g.4xlarge": 32,
    "r7g.large": 16,
    "r7g.xlarge": 32,
    "r7g.2xlarge": 64,
    "r8g.large": 16,
    "r8g.xlarge": 32,
    "r8g.2xlarge": 64,
}

DEFAULTS = {
    "instanceType": "m7g.xlarge",
    "volumeThroughput": 125,
    "dataVolumeGb": 30,
    "idleMinutes": 30,
    "leanVersion": "v4.36.0",
    "maxRunningHours": 8,
}

VERSION = re.compile(r"^v4\.\d+\.\d+$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# An SSM parameter name: letters, digits and _.-/ (a leading / or none)
PARAMETER = re.compile(r"^/?[A-Za-z0-9_.\-]+(/[A-Za-z0-9_.\-]+)*$")


class SettingsError(ValueError):
    """A setting outside its allowed values."""


@dataclass(frozen=True)
class Settings:
    instance_type: str
    volume_throughput: int
    data_volume_gb: int
    idle_minutes: int
    lean_version: str
    # Alert when the instance has run continuously for this long
    max_running_hours: int = 8
    # Subscribed to the alert topic, if set
    alert_email: str | None = None
    # A SecureString SSM parameter holding an OpenAI API key; turns on
    # semantic search, which sends queries and statements to OpenAI
    openai_key_parameter: str | None = None
    # Only for tests: an AMI to use instead of looking up Amazon Linux 2023
    ami_id: str | None = None


def _int(name: str, value: Any, low: int, high: int, unit: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a whole number, not {value!r}") from None
    if str(number) != str(value).strip() and not isinstance(value, int):
        raise SettingsError(f"{name} must be a whole number, not {value!r}")
    if not low <= number <= high:
        raise SettingsError(f"{name} must be from {low} to {high} {unit}, not {number}")
    return number


def from_context(get: Any) -> Settings:
    """Settings from a context getter, such as `app.node.try_get_context`.
    Missing values take their defaults."""

    def value(name: str) -> Any:
        found = get(name)
        return DEFAULTS.get(name) if found is None else found

    instance_type = str(value("instanceType"))
    if instance_type not in INSTANCE_MEMORY_GIB:
        allowed = ", ".join(sorted(INSTANCE_MEMORY_GIB))
        raise SettingsError(
            f"instanceType must be a Graviton type with at least 8 GiB of memory ({allowed}), not {instance_type!r}"
        )
    version = str(value("leanVersion"))
    if not VERSION.match(version):
        raise SettingsError(f"leanVersion must be a Mathlib release tag such as v4.36.0, not {version!r}")
    ami = get("amiId")
    email = get("alertEmail")
    if email is not None and not EMAIL.match(str(email)):
        raise SettingsError(f"alertEmail must be an email address, not {email!r}")
    key_parameter = get("openaiKeyParameter")
    if key_parameter is not None and (len(str(key_parameter)) > 1011 or not PARAMETER.match(str(key_parameter))):
        raise SettingsError(f"openaiKeyParameter must be an SSM parameter name, not {key_parameter!r}")
    return Settings(
        instance_type=instance_type,
        volume_throughput=_int("volumeThroughput", value("volumeThroughput"), 125, 1000, "MB/s"),
        data_volume_gb=_int("dataVolumeGb", value("dataVolumeGb"), 30, 200, "GB"),
        idle_minutes=_int("idleMinutes", value("idleMinutes"), 5, 240, "minutes"),
        lean_version=version,
        max_running_hours=_int("maxRunningHours", value("maxRunningHours"), 1, 24, "hours"),
        alert_email=str(email) if email else None,
        openai_key_parameter=str(key_parameter) if key_parameter else None,
        ami_id=str(ami) if ami else None,
    )
