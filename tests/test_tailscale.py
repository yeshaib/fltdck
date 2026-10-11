from fltdck import tailscale

STATUS = {"BackendState": "Running", "CertDomains": ["mac.tail1.ts.net"],
          "Self": {"DNSName": "mac.tail1.ts.net.", "TailscaleIPs": ["100.64.0.5", "fd7a::5"]}}


def test_parse_status_direct_and_serve():
    serve = {"Web": {"mac.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3583"}}}}}
    s = tailscale.parse_status(STATUS, serve, 3583)
    assert s["running"] and s["https_available"] and s["dns_name"] == "mac.tail1.ts.net"
    assert s["direct_url"] == "http://mac.tail1.ts.net:3583" and s["serve_url"] == "https://mac.tail1.ts.net"


def test_parse_status_ignores_other_serves():
    serve = {"Web": {"mac.tail1.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}}}
    s = tailscale.parse_status({**STATUS, "CertDomains": None, "BackendState": "Stopped"}, serve, 3583)
    assert s["serve_url"] is None and not s["https_available"] and not s["running"]
