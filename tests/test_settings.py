from __future__ import annotations

import pytest

from manicule_cloud.settings import DEFAULTS, Settings, SettingsError, from_context


def settings(**context) -> Settings:
    return from_context(context.get)


class TestDefaults:
    def test_defaults(self):
        s = settings()
        assert s == Settings("m7g.xlarge", 125, 30, 30, "v4.36.0")

    def test_defaults_match_the_table(self):
        assert DEFAULTS == {
            "instanceType": "m7g.xlarge",
            "volumeThroughput": 125,
            "dataVolumeGb": 30,
            "idleMinutes": 30,
            "leanVersion": "v4.36.0",
        }


class TestBounds:
    @pytest.mark.parametrize("value", [125, 1000, "250"])
    def test_throughput_in_range(self, value):
        assert settings(volumeThroughput=value).volume_throughput == int(value)

    @pytest.mark.parametrize("value", [124, 1001, 2000, "fast", "250.5"])
    def test_throughput_out_of_range(self, value):
        with pytest.raises(SettingsError, match="volumeThroughput"):
            settings(volumeThroughput=value)

    def test_throughput_error_says_the_range(self):
        with pytest.raises(SettingsError, match="from 125 to 1000 MB/s"):
            settings(volumeThroughput=2000)

    @pytest.mark.parametrize("value", [30, 200])
    def test_volume_size_bounds(self, value):
        assert settings(dataVolumeGb=value).data_volume_gb == value

    @pytest.mark.parametrize("value", [29, 201])
    def test_volume_size_out_of_range(self, value):
        with pytest.raises(SettingsError, match="dataVolumeGb"):
            settings(dataVolumeGb=value)

    @pytest.mark.parametrize("value", [5, 240])
    def test_idle_bounds(self, value):
        assert settings(idleMinutes=value).idle_minutes == value

    @pytest.mark.parametrize("value", [4, 241])
    def test_idle_out_of_range(self, value):
        with pytest.raises(SettingsError, match="idleMinutes"):
            settings(idleMinutes=value)


class TestInstanceType:
    def test_another_graviton_type(self):
        assert settings(instanceType="m7g.large").instance_type == "m7g.large"

    @pytest.mark.parametrize("value", ["m7i.xlarge", "t4g.medium", "m7g.medium", "nonsense"])
    def test_rejected(self, value):
        with pytest.raises(SettingsError, match="instanceType"):
            settings(instanceType=value)


class TestVersion:
    def test_release_tag(self):
        assert settings(leanVersion="v4.35.0").lean_version == "v4.35.0"

    @pytest.mark.parametrize("value", ["4.36.0", "v4.36.0-rc1", "master", "v5"])
    def test_rejected(self, value):
        with pytest.raises(SettingsError, match="leanVersion"):
            settings(leanVersion=value)
