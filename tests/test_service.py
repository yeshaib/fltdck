import plistlib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from fltdck import osplatform, service
from fltdck.config import load_config
from fltdck.server import InsecureBind, check_bind

CMD = ["/home/u/.local/share/uv/tools/fltdck/bin/python", "-m", "fltdck", "serve"]


def test_launchd_plist_is_valid():
    xml = service.launchd_plist(CMD, Path("/Users/u/Library/Logs/fltdck/fltdck.log"), "/opt/homebrew/bin:/usr/bin")
    p = plistlib.loads(xml.encode())
    assert p["Label"] == service.LABEL and p["ProgramArguments"] == CMD
    assert p["KeepAlive"] == {"SuccessfulExit": False} and p["RunAtLoad"] is True


def test_systemd_unit_quotes_spaces():
    unit = service.systemd_unit(["/opt/my tools/python", "-m", "fltdck", "serve"], "/usr/bin")
    assert 'ExecStart="/opt/my tools/python" -m fltdck serve' in unit
    assert "Restart=on-failure" in unit and "WantedBy=default.target" in unit


def test_windows_task_xml_is_valid():
    xml = service.windows_task_xml([r"C:\Users\u\AppData\Roaming\uv\tools\fltdck\Scripts\pythonw.exe",
                                    "-X", "utf8", "-m", "fltdck", "serve", "--log-file", r"C:\Users\u\logs\fltdck.log"],
                                   r"PC\u")
    root = ET.fromstring(xml.split("?>", 1)[1])          # declared UTF-16; parse the body
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find(".//t:Command", ns).text.endswith("pythonw.exe")
    assert "--log-file" in root.find(".//t:Arguments", ns).text
    assert root.find(".//t:RestartOnFailure/t:Count", ns).text == "999"
    assert root.find(".//t:Hidden", ns).text == "true"


def test_serve_command_uses_this_interpreter(monkeypatch):
    monkeypatch.setattr(osplatform, "IS_WINDOWS", False)
    cmd = service.serve_command(None)
    assert cmd[1:] == ["-m", "fltdck", "serve"]
    assert service.serve_command("/c/x.yaml")[-3:] == ["--config", "/c/x.yaml", "serve"]


def test_dry_run_changes_nothing(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(service, "plist_path", lambda: tmp_path / "agent.plist")
    monkeypatch.setattr(service, "unit_path", lambda: tmp_path / "fltdck.service")
    service.install(None, dry=True)
    out = capsys.readouterr().out
    assert "$ " in out and not any(tmp_path.iterdir())


def test_first_run_creates_documented_config(monkeypatch, tmp_path):
    monkeypatch.setattr(osplatform, "config_dir", lambda: tmp_path / "cfg")
    monkeypatch.setattr(osplatform, "data_dir", lambda: tmp_path / "data")
    monkeypatch.delenv("FLTDCK_CONFIG", raising=False)
    cfg = load_config()
    text = (tmp_path / "cfg" / "config.yaml").read_text(encoding="utf-8")
    assert "scan_roots:" in text and "__SCAN_ROOTS__" not in text
    assert cfg.host == "127.0.0.1" and cfg.cache_path == tmp_path / "data" / "snapshot.json"


def test_explicit_missing_config_is_not_created(tmp_path):
    cfg = load_config(tmp_path / "nope.yaml")
    assert cfg.source is None and not (tmp_path / "nope.yaml").exists()


def test_refuses_network_bind_without_token():
    from fltdck.config import Config
    check_bind(Config(scan_roots=[], host="127.0.0.1"))
    with pytest.raises(InsecureBind):
        check_bind(Config(scan_roots=[], host="0.0.0.0"))
    check_bind(Config(scan_roots=[], host="0.0.0.0", token="t"))


def test_service_keeps_env_chosen_config(monkeypatch, capsys, tmp_path):
    from fltdck import cli
    cfg_file = tmp_path / "custom.yaml"
    cfg_file.write_text("scan_roots: []\n", encoding="utf-8")
    monkeypatch.setenv("FLTDCK_CONFIG", str(cfg_file))
    monkeypatch.setattr(service, "plist_path", lambda: tmp_path / "agent.plist")
    monkeypatch.setattr(service, "unit_path", lambda: tmp_path / "fltdck.service")
    with pytest.raises(SystemExit):
        cli.main(["service", "install", "--dry-run"])
    assert str(cfg_file) in capsys.readouterr().out


def test_health_tells_fltdck_from_other_programs(monkeypatch):
    import io, json as _json
    class R(io.BytesIO):
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
    replies = iter([_json.dumps({"server": {"app": "fltdck", "version": "1"}}).encode(),
                    _json.dumps({"server": {"version": "0.1.0"}}).encode()])
    monkeypatch.setattr(service.urllib.request, "urlopen", lambda url, timeout: R(next(replies)))
    assert service.health(8765)["server"]["version"] == "1"
    assert service.health(8765) == {"other": True}


def test_refuses_to_start_when_port_is_taken():
    import socket
    from fltdck.server import PortInUse, check_port_free
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        with pytest.raises(PortInUse):
            check_port_free(port)
    check_port_free(port)                    # closed again: free


def test_default_port():
    from fltdck.config import Config
    assert Config(scan_roots=[]).port == 3583
