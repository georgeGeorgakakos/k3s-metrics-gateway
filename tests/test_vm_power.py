"""swch-vm-power (energy/derived/images/vm-power/vm_power.py): host lookup, load, output.
The Cloud Energy model itself is not run here (it is trained inside the image); a fixed curve stands in."""
import importlib.util
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "energy/derived/images/vm-power/vm_power.py"
spec = importlib.util.spec_from_file_location("vm_power", SRC)
V = importlib.util.module_from_spec(spec)
sys.modules["vm_power"] = V
spec.loader.exec_module(V)

INTEL = ("Product Name    Launch Date    Total Cores    Max Turbo Frequency    Processor Base Frequency    Cache    TDP\n"
         "Intel® Xeon® Gold 6230R Processor    Q1'20    26    4.00 GHz    2.10 GHz    35.75 MB    150 W\n"
         "Intel® Xeon® 6780E Processor    Q2'24    144    3 GHz    2.2 GHz    108 MB    330 W\n")
AMD = ('"Name","# of CPU Cores","# of Threads","Base Clock","Default TDP","Default CPU Power","Socket Count","Launch Date"\n'
       '"AMD EPYC™ 7763","64","128","2.45 GHz","280W","","1P / 2P","03/15/2021"\n'
       '"AMD EPYC™ 7702P","64","128","2.0 GHz","200W","","1P",""\n')
SPEC = ("HW_CPUName,CPUMake,CPUChips,CPUCores,CPUThreads,HW_CPUFreq,TDP,Hardware_Availability_Year\n"
        "Intel Xeon Processor E5-2620,intel,2,12,24,2000,95.0,2019\n")


@pytest.fixture
def sheets(tmp_path):
    d = tmp_path / "cpu-spec-sheets"
    d.mkdir()
    (d / "intel.tsv").write_text(INTEL, encoding="utf-8")
    (d / "amd_server.csv").write_text(AMD, encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "spec_data_cleaned.csv").write_text(SPEC, encoding="utf-8")
    return V.load_sheets(d)


@pytest.mark.parametrize("name,key", [
    ("Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz", "xeon gold 6230r"),
    ("AMD EPYC 7763 64-Core Processor", "epyc 7763"),
    ("Intel® Xeon® Gold 6230R Processor", "xeon gold 6230r"),
    ("Intel(R) Xeon(R) Processor @ 2.10GHz", "xeon"),
])
def test_norm(name, key):
    assert V.norm(name) == key


def test_lookup_from_sheets(sheets):
    h = V.describe_host("Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz", sheets, {})
    assert (h.source, h.chips, h.cores, h.threads, h.tdp, h.freq_mhz, h.release_year) == \
        ("spec-sheet", 2, 52, 104, 150, 2100, 2020)
    a = V.describe_host("AMD EPYC 7763 64-Core Processor", sheets, {})
    assert (a.make, a.chips, a.threads, a.tdp) == ("amd", 2, 256, 280)
    p = V.describe_host("AMD EPYC 7702P 64-Core Processor", sheets, {})
    assert p.chips == 1 and p.threads == 128                       # single-socket part
    e = V.describe_host("Intel(R) Xeon(R) 6780E", sheets, {})
    assert e.threads == e.cores == 288                             # E-cores: no Hyper-Threading
    old = V.describe_host("Intel(R) Xeon(R) CPU E5-2620 0 @ 2.00GHz", sheets, {})
    assert old.source == "unmatched"                               # "0" stepping suffix is not in the data
    old = V.describe_host("Intel Xeon Processor E5-2620", sheets, {})
    assert (old.source, old.cores, old.threads, old.tdp) == ("spec-sheet", 12, 24, 95)   # from SPECpower rows


def test_masked_cpu_needs_override(sheets):
    h = V.describe_host("Intel(R) Xeon(R) Processor @ 2.10GHz", sheets, {})
    assert h.source == "unmatched" and h.threads is None and h.make == "intel"
    h = V.describe_host("Intel(R) Xeon(R) Processor @ 2.10GHz", sheets, {"cpu": "Xeon Gold 6230R", "chips": 1})
    assert (h.source, h.chips, h.cores, h.threads) == ("spec-sheet+override", 1, 26, 52)
    h = V.describe_host("QEMU Virtual CPU version 2.5+", sheets,
                        {"make": "intel", "chips": 2, "cores": 48, "threads": 96, "tdp": 210})
    assert (h.source, h.threads, h.tdp, h.make) == ("override", 96, 210, "intel")


def test_overrides_file(tmp_path):
    f = tmp_path / "hosts.yaml"
    f.write_text("default: {chips: 2}\nnodes:\n  vm-a: {cpu: Xeon Gold 6230R, vhost_ratio: 0.05}\n")
    assert V.load_overrides("vm-a", f) == {"chips": 2, "cpu": "Xeon Gold 6230R", "vhost_ratio": 0.05}
    assert V.load_overrides("vm-b", f) == {"chips": 2}
    assert V.load_overrides("vm-a", tmp_path / "missing.yaml") == {}


def test_load_and_curve(tmp_path):
    (tmp_path / "stat").write_text("cpu  1000 0 500 10000 100 0 0 7 0 0\ncpu0 1 2 3 4\n")
    (tmp_path / "cpuinfo").write_text("".join(
        f"processor\t: {i}\nmodel name\t: Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz\n\n" for i in range(4)))
    assert V.cpu_times(tmp_path) == (1500, 11600)                 # steal (7) left out
    assert V.read_cpuinfo(tmp_path) == ("Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz", 4)
    assert V.utilization((100, 1000), (150, 1100)) == 50.0
    assert V.utilization((100, 1000), (100, 1000)) is None
    curve = {float(i): 100.0 + 2.5 * i for i in range(0, 110, 10)}
    assert V.interp(curve, 0) == 100.0 and V.interp(curve, 100) == 350.0
    assert V.interp(curve, 15) == pytest.approx(137.5) and V.interp(curve, 120) == 350.0


def test_exposition(sheets):
    h = V.describe_host("Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz", sheets, {})
    txt = V.exposition(h, "ok", 4, 4 / 104, 15.0, 137.5, 12.5)
    assert "cloud_energy_power_watts 5.288\n" in txt and "cloud_energy_host_power_watts 137.500" in txt
    assert "cloud_energy_joules_total 12.500" in txt and 'host_cpu="xeon gold 6230r"' in txt
    pending = V.exposition(V.describe_host("Intel(R) Xeon(R) Processor", sheets, {}), "needs-host-spec", 2, None)
    assert 'status="needs-host-spec"' in pending and "cloud_energy_power_watts" not in pending


def test_arm_cpuinfo_names_the_core(tmp_path, sheets):
    (tmp_path / "cpuinfo").write_text("".join(
        f"processor\t: {i}\nBogoMIPS\t: 243.75\nCPU implementer\t: 0x41\nCPU architecture: 8\nCPU part\t: 0xd0c\n\n"
        for i in range(2)))
    name, vcpus = V.read_cpuinfo(tmp_path)
    assert (name, vcpus) == ("ARM Neoverse-N1 (implementer 0x41, part 0xd0c)", 2)
    h = V.describe_host(name, sheets, {})
    assert h.source == "unmatched" and h.threads is None and any("ARM host" in n for n in h.notes)
    h = V.describe_host(name, sheets, {"make": "ampere", "chips": 1, "cores": 80, "threads": 80, "tdp": 210,
                                       "freq_mhz": 3000, "release_year": 2021})
    assert (h.source, h.make, h.threads) == ("override", "ampere", 80)
    assert V.arm_core("model name\t: Intel(R) Xeon(R)\n") == ""
