"""Machine memory detection (atpg_coverage_debug_agent.machine)."""

import gzip
import os

from atpg_coverage_debug_agent import machine as m

GB = m.GB


def _meminfo(tmp_path, total_gb, avail_gb):
    path = tmp_path / "meminfo"
    path.write_text(
        f"MemTotal:       {int(total_gb * 1024 * 1024)} kB\n"
        f"MemFree:        1000 kB\n"
        f"MemAvailable:   {int(avail_gb * 1024 * 1024)} kB\n"
        "SwapTotal:      0 kB\n")
    return str(path)


def _probe(tmp_path, total_gb, avail_gb, cgroup_max=None, monkeypatch=None):
    root = tmp_path / "cg"
    root.mkdir(exist_ok=True)
    if cgroup_max is not None:
        (root / "memory.max").write_text(cgroup_max)
        (root / "memory.current").write_text(str(2 * GB))
    if monkeypatch is not None:
        monkeypatch.setattr(m, "_own_cgroup", lambda r: r)
    return m.probe(_meminfo(tmp_path, total_gb, avail_gb), str(root))


def test_parse_meminfo_converts_kb_to_bytes():
    out = m.parse_meminfo("MemTotal: 2 kB\nHugePages_Total: 3\nbad line\n")
    assert out == {"MemTotal": 2048, "HugePages_Total": 3}


def test_probe_reads_total_available_and_cpus(tmp_path, monkeypatch):
    info = _probe(tmp_path, 64, 40, monkeypatch=monkeypatch)
    assert info.total == 64 * GB
    assert info.available == 40 * GB
    assert info.cpus and info.cpus >= 1
    assert info.host


def test_cgroup_limit_caps_the_machine(tmp_path, monkeypatch):
    info = _probe(tmp_path, 256, 200, cgroup_max=str(8 * GB),
                  monkeypatch=monkeypatch)
    assert info.cgroup_limit == 8 * GB
    assert info.limit == 8 * GB
    assert info.usable == 6 * GB
    assert m.assess(info, {}).level == m.LEVEL_VERY_LOW


def test_cgroup_max_means_unlimited(tmp_path, monkeypatch):
    info = _probe(tmp_path, 64, 40, cgroup_max="max", monkeypatch=monkeypatch)
    assert info.cgroup_limit is None
    assert info.limit == min(v for v in (64 * GB, info.rlimit_as) if v)


def test_levels_follow_the_thresholds():
    assert m.assess(m.MachineInfo(total=256 * GB), {}).level == m.LEVEL_OK
    assert m.assess(m.MachineInfo(total=24 * GB), {}).level == m.LEVEL_LOW
    assert m.assess(m.MachineInfo(total=8 * GB), {}).level == m.LEVEL_VERY_LOW
    low = m.assess(m.MachineInfo(total=24 * GB), {})
    assert "24.0 GB" in low.reasons[0] and low.advice


def test_min_gb_env_overrides_the_threshold():
    info = m.MachineInfo(total=48 * GB)
    assert m.assess(info, {}).ok
    assert m.assess(info, {m.MIN_GB_ENV: "64"}).level == m.LEVEL_LOW


def test_unknown_memory_is_never_a_warning():
    assert m.assess(m.MachineInfo(), {}).ok
    assert m.check_fit(m.Estimate(10 ** 15, "x"), m.MachineInfo()).fits
    assert m.watchdog_alarm(m.MachineInfo()) is None


def test_enabled_env():
    assert m.enabled({})
    assert not m.enabled({m.CHECK_ENV: "0"})


def test_uncompressed_size_of_gzip_and_plain(tmp_path):
    plain = tmp_path / "f.txt"
    plain.write_text("x" * 1000)
    gz = tmp_path / "f.gz"
    with gzip.open(gz, "wt") as handle:
        handle.write("y" * 50000)
    assert m.uncompressed_size(str(plain)) == 1000
    assert m.uncompressed_size(str(gz)) == 50000
    assert m.uncompressed_size(str(tmp_path / "missing")) == 0


def test_estimate_matches_the_calibration_runs(tmp_path, monkeypatch):
    # (uncompressed faults, netlist, measured peak) from three real partitions.
    runs = [(168.7, 90.5, 3442), (932.3, 299.1, 12812), (1168.4, 339.7, 16466)]
    for faults_mb, netlist_mb, rss_mb in runs:
        sizes = {"f": int(faults_mb * m.MB), "n": int(netlist_mb * m.MB)}
        monkeypatch.setattr(m, "uncompressed_size", lambda p: sizes[p])
        est = m.estimate_analysis("f", "n")
        assert abs(est.bytes / m.MB - rss_mb) / rss_mb < 0.15


def test_check_fit_and_combine():
    info = m.MachineInfo(host="h", total=64 * GB, available=20 * GB)
    assert m.check_fit(m.Estimate(10 * GB, "x"), info).fits
    miss = m.check_fit(m.Estimate(30 * GB, "x"), info)
    assert not miss.fits and "20.0 GB" in miss.message and "h" in miss.message
    both = m.combine([m.Estimate(5 * GB, "a"), m.Estimate(7 * GB, "b")])
    assert both.bytes == 12 * GB - m.EST_BASE_BYTES
    assert m.combine([m.Estimate(5 * GB, "a"), m.Estimate(7 * GB, "b")],
                     keep_all=False).bytes == 7 * GB


def test_watchdog_and_visualizer_alarms():
    info = m.MachineInfo(total=100 * GB, available=5 * GB)
    assert "5.0 GB" in m.watchdog_alarm(info)
    assert m.watchdog_alarm(m.MachineInfo(total=100 * GB,
                                          available=50 * GB)) is None
    assert m.visualizer_alarm(m.MachineInfo(available=40 * GB)) is None
    second = m.visualizer_alarm(m.MachineInfo(available=20 * GB), 1)
    assert second and "already running" in second


def test_suggested_memory_choice():
    assert m.suggested_memory_gb(20 * GB, [32, 64, 128]) == 32
    assert m.suggested_memory_gb(30 * GB, [32, 64, 128]) == 64
    assert m.suggested_memory_gb(900 * GB, [32, 64]) == 64


def test_probe_on_this_host_does_not_raise():
    info = m.probe()
    assert isinstance(info.as_dict(), dict)
    assert os.path.exists("/proc/meminfo") is (info.total is not None)
