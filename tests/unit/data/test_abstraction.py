# TOY DATA — unit tests for entity abstraction rules (Section 8.1).
"""Unit tests for OS-family entity abstraction rules."""

from __future__ import annotations

import pytest

from provchain.data.abstraction import (
    abstract_file,
    abstract_netflow,
    abstract_process,
    bucket_port,
    build_file_rules,
    classify_ip_address,
    is_unk_label,
)


@pytest.mark.parametrize(
    ("raw", "os_family", "expected"),
    [
        ("/usr/local/sbin/nginx", "freebsd", "proc:nginx"),
        ("nginx", "freebsd", "proc:nginx"),
        ("C:\\Windows\\System32\\cmd.exe", "windows", "proc:cmd.exe"),
        ("/system/bin/app_process64", "android", "proc:app_process64"),
        (None, "linux", "proc:UNK"),
        ("None", "linux", "proc:UNK"),
        ("", "linux", "proc:UNK"),
    ],
)
def test_abstract_process(raw: str | None, os_family: str, expected: str) -> None:
    assert abstract_process(raw, os_family=os_family) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("path_name", "cmdline", "os_family", "expected"),
    [
        (None, "nginx -g 'daemon off;'", "freebsd", "proc:nginx"),
        ("None", "/usr/bin/python2.7 script.py", "freebsd", "proc:python2.7"),
        ("", '"C:\\Program Files\\App\\agent.exe" --flag', "windows", "proc:agent.exe"),
        ("/usr/sbin/sshd", "ignored_cmd arg", "linux", "proc:sshd"),
        (None, None, "freebsd", "proc:UNK"),
    ],
)
def test_abstract_process_cmdline_fallback(
    path_name: str | None,
    cmdline: str | None,
    os_family: str,
    expected: str,
) -> None:
    assert abstract_process(path_name, cmdline=cmdline, os_family=os_family) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "os_family", "expected"),
    [
        (None, "linux", "file:UNK"),
        ("None", "freebsd", "file:UNK"),
        ("/tmp/pEja72mA", "freebsd", "file:TMP"),
        ("/var/tmp/drop.sh", "linux", "file:TMP.sh"),
        ("/home/alice/Downloads/payload.bin", "linux", "file:HOME.bin"),
        ("/root/.ssh/id_rsa", "linux", "file:HOME"),
        ("/data/local/tmp/exploit.elf", "android", "file:TMP.elf"),
        ("/data/data/com.example/cache.db", "android", "file:HOME.db"),
        ("C:\\Users\\bob\\AppData\\Local\\Temp\\x.exe", "windows", "file:TMP.exe"),
        ("C:\\Users\\bob\\Documents\\report.docx", "windows", "file:HOME.docx"),
        ("/usr/lib/x86_64-linux-gnu/libc.so.6", "linux", "file:/usr/lib/*.so"),
        ("/proc/12345/status", "linux", "file:/proc/*/*"),
        ("/var/550e8400-e29b-41d4-a716-446655440000/data.log", "linux", "file:/var/*/*.log"),
        ("/opt/deadbeefcafebabe/run.py", "linux", "file:/opt/*/*.py"),
        ("/etc/pid_4242/config.conf", "linux", "file:/etc/*/*.conf"),
    ],
)
def test_abstract_file(raw: str | None, os_family: str, expected: str) -> None:
    assert abstract_file(raw, os_family=os_family) == expected  # type: ignore[arg-type]


def test_file_rules_order_documented() -> None:
    rules = build_file_rules("linux")
    assert [r.name for r in rules] == ["null_or_empty", "temp_tree", "home_tree", "dir2_plus_ext"]


@pytest.mark.parametrize(
    ("raw_ip", "expected"),
    [
        ("127.0.0.1", "loopback"),
        ("::1", "loopback"),
        ("10.0.0.5", "private"),
        ("192.168.1.10", "private"),
        ("172.16.0.4", "private"),
        ("8.8.8.8", "public"),
        ("81.49.200.166", "public"),
        ("0.0.0.0", "unknown"),
        (None, "unknown"),
        ("not-an-ip", "unknown"),
    ],
)
def test_classify_ip_address(raw_ip: str | None, expected: str) -> None:
    assert classify_ip_address(raw_ip) == expected


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (80, "80"),
        ("443", "443"),
        ("22", "22"),
        (1023, "1023"),
        (1024, "EPH"),
        ("43530", "EPH"),
        (0, "EPH"),
        (None, "EPH"),
        ("None", "EPH"),
    ],
)
def test_bucket_port(port: str | int | None, expected: str) -> None:
    assert bucket_port(port) == expected


def test_abstract_netflow_never_leaks_raw_ip() -> None:
    raw_ip = "203.0.113.42"
    label = abstract_netflow(raw_ip, "443")
    assert label == "net:443:public" or label == "net:443:private"
    assert raw_ip not in label

    assert abstract_netflow("81.49.200.166", "43530") == "net:EPH:public"
    assert abstract_netflow("127.0.0.1", "80") == "net:80:loopback"
    assert abstract_netflow(None, None) == "net:UNK"
    assert abstract_netflow("0.0.0.0", "0") == "net:UNK"


def test_is_unk_label() -> None:
    assert is_unk_label("proc:UNK")
    assert is_unk_label("file:UNK")
    assert is_unk_label("net:UNK")
    assert is_unk_label("UNK:node")
    assert not is_unk_label("proc:nginx")
