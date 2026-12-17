"""energy/derived/images/pipower/pipower_textfile.py: pipower JSON samples -> textfile, values unchanged."""
import importlib.util
import json
from pathlib import Path

from prometheus_client.parser import text_string_to_metric_families

SRC = Path(__file__).resolve().parents[1] / "energy/derived/images/pipower/pipower_textfile.py"
spec = importlib.util.spec_from_file_location("pipower_textfile", SRC)
PT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PT)

# one line of `pipower watch --format json` on a Pi 4 (model) and on a Pi 5 (PMIC)
PI4 = json.loads('{"ts": 1797520925.269925, "watts": 2.6362745098039215, "backend": "model", '
                 '"util": 0.009803921568627416, "freq_mhz": 1500.0, "core_v": 0.85, "temp_c": 48.2, "throttled": 0}')
PI5 = json.loads('{"ts": 1797520928.2309737, "watts": 1.92408409473923, "backend": "pmic", '
                 '"util": 0.019, "freq_mhz": null, "core_v": null, "temp_c": 51.0, "throttled": 327680}')


def parse(text):
    return {s.name: s for f in text_string_to_metric_families(text) for s in f.samples}


def test_every_field_copied_unchanged():
    s = parse(PT.render(PI4, {"board": "Raspberry Pi 4 Model B Rev 1.4", "p_idle": "2.7"}, 1))
    assert s["pipower_power_watts"].value == 2.6362745098039215
    assert s["pipower_cpu_utilization_ratio"].value == 0.009803921568627416
    assert s["pipower_arm_frequency_megahertz"].value == 1500.0
    assert s["pipower_core_volts"].value == 0.85 and s["pipower_soc_temperature_celsius"].value == 48.2
    assert s["pipower_throttled_flags"].value == 0
    assert s["pipower_sample_timestamp_seconds"].value == 1797520925.269925
    assert s["pipower_up"].value == 1 and s["pipower_info"].labels["board"] == "Raspberry Pi 4 Model B Rev 1.4"
    assert {x.labels["backend"] for x in s.values()} == {"model"}


def test_missing_fields_are_left_out_not_zeroed():
    s = parse(PT.render(PI5, {}, 1))
    assert "pipower_arm_frequency_megahertz" not in s and "pipower_core_volts" not in s
    assert s["pipower_throttled_flags"].value == 327680 and s["pipower_power_watts"].labels["backend"] == "pmic"


def test_error_state():
    s = parse(PT.render(None, {"error": 'pipower: no power profile for "Pi Zero"'}, 0))
    assert s["pipower_up"].value == 0 and s["pipower_up"].labels["backend"] == "none"
    assert "no power profile" in s["pipower_info"].labels["error"] and "pipower_power_watts" not in s


def test_node_constants_to_flags(tmp_path):
    f = tmp_path / "nodes.yaml"
    f.write_text("default: {backend: auto}\nnodes:\n  pi4-01: {p_idle: 2.6, p_max: 6.3, v_max: 0.9}\n"
                 "  pi4-02: {profile: pi4-rpiltd}\n")
    cmd = PT.command(PT.node_overrides("pi4-01", f))
    assert cmd[-6:] == ["--p-idle", "2.6", "--p-max", "6.3", "--v-max", "0.9"] and "--backend" in cmd
    assert PT.command(PT.node_overrides("pi4-02", f))[-2:] == ["--profile", "pi4-rpiltd"]
    assert "--p-idle" not in PT.command(PT.node_overrides("other", f))
    assert PT.node_overrides("x", tmp_path / "missing.yaml") == {}


def test_write_is_atomic(tmp_path):
    out = tmp_path / "pipower.prom"
    PT.write("a 1\n", out)
    assert out.read_text() == "a 1\n" and not list(tmp_path.glob("*.tmp"))
