from __future__ import annotations

import pytest

from manicule_cloud.settings import DEFAULTS, Settings, SettingsError, from_context


def settings(**context) -> Settings:
    return from_context(context.get)


class TestDefaults:
    def test_defaults(self):
        s = settings()
        assert s == Settings("m7g.xlarge", 125, 30, 30, "v4.36.0", 8, None)

    def test_defaults_match_the_table(self):
        assert DEFAULTS == {
            "instanceType": "m7g.xlarge",
            "volumeThroughput": 125,
            "dataVolumeGb": 30,
            "idleMinutes": 30,
            "leanVersion": "v4.36.0",
            "maxRunningHours": 8,
            "maxima": "on",
            "maximaPackages": "ax-plots,fullsimp,polyfit",
            "maximaVersion": "5.50.0",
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


class TestAlerts:
    @pytest.mark.parametrize("value", [1, 24])
    def test_running_hours_bounds(self, value):
        assert settings(maxRunningHours=value).max_running_hours == value

    @pytest.mark.parametrize("value", [0, 25])
    def test_running_hours_out_of_range(self, value):
        with pytest.raises(SettingsError, match="maxRunningHours"):
            settings(maxRunningHours=value)

    def test_email(self):
        assert settings(alertEmail="ops@example.com").alert_email == "ops@example.com"

    @pytest.mark.parametrize("value", ["ops", "ops@", "a b@example.com"])
    def test_bad_email(self, value):
        with pytest.raises(SettingsError, match="alertEmail"):
            settings(alertEmail=value)

    def test_openai_key_parameter(self):
        assert settings().openai_key_parameter is None
        assert settings(openaiKeyParameter="/manicule/openai-key").openai_key_parameter == "/manicule/openai-key"
        assert settings(openaiKeyParameter="openai_key").openai_key_parameter == "openai_key"

    @pytest.mark.parametrize("value", ["has space", "/trailing/", "//double", "a*b"])
    def test_bad_openai_key_parameter(self, value):
        with pytest.raises(SettingsError, match="openaiKeyParameter"):
            settings(openaiKeyParameter=value)

    def test_maxima_defaults(self):
        s = settings()
        assert s.maxima is True
        assert s.maxima_packages == ("ax-plots", "fullsimp", "polyfit")
        assert s.maxima_version == "5.50.0"

    def test_maxima_off(self):
        assert settings(maxima="off").maxima is False
        assert settings(maxima="OFF").maxima is False

    def test_maxima_packages(self):
        assert settings(maximaPackages="ax-plots, numerics").maxima_packages == ("ax-plots", "numerics")

    @pytest.mark.parametrize("value", ["Ax-Plots", "ax plots", "ax-plots,ax-plots", "../evil", ",".join("p" * 21)])
    def test_bad_maxima_packages(self, value):
        with pytest.raises(SettingsError, match="maximaPackages"):
            settings(maximaPackages=value if not value.startswith("ppp") else ",".join(f"p{i}" for i in range(21)))

    @pytest.mark.parametrize(
        ("name", "value"), [("maxima", "maybe"), ("maximaVersion", "6.0"), ("maximaVersion", "v5.50.0")]
    )
    def test_bad_maxima_settings(self, name, value):
        with pytest.raises(SettingsError, match=name):
            settings(**{name: value})
