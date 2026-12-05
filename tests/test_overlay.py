"""The overlay web server: pages, actions, and the protections that stop other
websites from controlling the game through it."""

import http.client
import json
import re

import pytest

from crvc.config import Config
from crvc.controller import Controller, EventBus
from crvc.devices import SimDevice
from crvc.overlay import SECURITY_HEADERS, serve
from crvc.sim import Simulator
from crvc.vision import HandReader


@pytest.fixture(scope="module")
def overlay(tmp_path_factory):
    sim = Simulator(start_elixir=10)
    reader = HandReader(tmp_path_factory.mktemp("tpl"))
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    ctrl = Controller(Config(tap_delay_s=0.0), SimDevice(sim), reader, EventBus(), verbose=False)
    ctrl.start()
    ctrl.wait_snapshot_after(0, 2.0)
    server = serve(ctrl, 0)
    yield ctrl, sim, server
    server.shutdown()
    ctrl.stop()


def request(server, method, path, body=None, headers=None, token=True, host=None):
    port = server.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": host or f"127.0.0.1:{port}"}
    if body is not None:
        h["Content-Type"] = "application/json"
        body = json.dumps(body) if not isinstance(body, (bytes, str)) else body
    if token:
        h["X-CRVC-Token"] = server.token
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r, data


def test_page_loads_with_token_and_no_external_resources(overlay):
    _, _, server = overlay
    r, body = request(server, "GET", "/", token=False)
    assert r.status == 200
    html = body.decode()
    assert f'content="{server.token}"' in html
    assert "__CRVC_TOKEN__" not in html
    assert not re.search(r"https?://(?!127\.0\.0\.1)", html.split("<script>")[0]), "page must not load remote assets"


def test_security_headers_on_every_response(overlay):
    _, _, server = overlay
    for path in ("/", "/history", "/nope"):
        r, _ = request(server, "GET", path, token=False)
        for k in SECURITY_HEADERS:
            assert r.getheader(k) == SECURITY_HEADERS[k], (path, k)
    assert "frame-ancestors 'none'" in SECURITY_HEADERS["Content-Security-Policy"]


@pytest.mark.parametrize("host", ["evil.example:8765", "192.168.1.5:8765", "attacker.test"])
def test_dns_rebinding_hosts_are_refused(overlay, host):
    _, _, server = overlay
    for path in ("/", "/frame.jpg", "/history"):
        r, _ = request(server, "GET", path, token=False, host=host)
        assert r.status == 403, (host, path)


@pytest.mark.parametrize("host", ["localhost:8765", "127.0.0.1", "[::1]:8765"])
def test_loopback_hosts_are_allowed(overlay, host):
    _, _, server = overlay
    r, _ = request(server, "GET", "/history", token=False, host=host)
    assert r.status == 200


def test_frame_is_a_jpeg_and_shared(overlay):
    ctrl, _, server = overlay
    r, a = request(server, "GET", "/frame.jpg", token=False)
    assert r.status == 200 and a[:2] == b"\xff\xd8"
    cache = server.RequestHandlerClass.frames
    assert cache.get() is cache.get()  # same snapshot -> same encoded bytes, not a re-encode


def test_typed_command_plays_a_card(overlay):
    ctrl, sim, server = overlay
    n = len(sim.played)
    r, body = request(server, "POST", "/say", {"text": "valkyrie middle"})
    assert r.status == 200 and json.loads(body)[0].startswith("Valkyrie")
    assert ctrl.wait_idle(5)
    assert [d.card.name for d in sim.played[n:]] == ["Valkyrie"]


@pytest.mark.parametrize("headers,token,status", [
    ({}, False, 403),  # no token
    ({"X-CRVC-Token": "wrong"}, False, 403),
    ({"Origin": "https://evil.example"}, True, 403),  # another website
    ({"Content-Type": "text/plain"}, True, 415),  # the no-preflight form a cross-site page could send
])
def test_cross_site_posts_are_refused(overlay, headers, token, status):
    ctrl, sim, server = overlay
    n = len(sim.played)
    r, _ = request(server, "POST", "/say", {"text": "valkyrie middle"}, headers=headers, token=token)
    assert r.status == status
    r, _ = request(server, "POST", "/action", {"action": "battle"}, headers=headers, token=token)
    assert r.status == status
    assert len(sim.played) == n


def test_same_origin_post_is_accepted(overlay):
    _, _, server = overlay
    port = server.server_address[1]
    r, _ = request(server, "POST", "/say", {"text": "cancel"}, headers={"Origin": f"http://127.0.0.1:{port}"})
    assert r.status == 200


@pytest.mark.parametrize("body,headers,status", [
    ("{not json", {}, 400),
    ("[1, 2]", {}, 400),
    (json.dumps({"text": ""}), {}, 400),
    (json.dumps({"text": "x" * 20_000}), {}, 413),
])
def test_bad_bodies(overlay, body, headers, status):
    _, _, server = overlay
    r, _ = request(server, "POST", "/say", body, headers=headers)
    assert r.status == status


def test_bad_content_length_is_a_client_error(overlay):
    import socket

    _, _, server = overlay
    port = server.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"POST /say HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
                  f"X-CRVC-Token: {server.token}\r\nContent-Length: abc\r\n\r\n".encode())
        assert s.recv(64).startswith(b"HTTP/1.0 400")


def test_actions(overlay):
    ctrl, _, server = overlay
    r, _ = request(server, "POST", "/action", {"action": "dance"})
    assert r.status == 400
    r, _ = request(server, "POST", "/action", {"action": "end"})
    assert r.status == 200 and ctrl.match.phase in ("over", "home")
    r, _ = request(server, "POST", "/action", {"action": "next"})
    assert r.status == 200


def test_unknown_routes(overlay):
    _, _, server = overlay
    assert request(server, "GET", "/etc/passwd", token=False)[0].status == 404
    assert request(server, "POST", "/shutdown", {})[0].status == 404


def test_refuses_to_listen_on_the_network(overlay):
    ctrl, _, _ = overlay
    with pytest.raises(ValueError):
        serve(ctrl, 0, host="0.0.0.0")


def test_page_accessibility_markup(overlay):
    _, _, server = overlay
    html = request(server, "GET", "/", token=False)[1].decode()
    assert '<html lang="en">' in html
    assert 'role="dialog"' in html and 'aria-modal="true"' in html and 'aria-labelledby="rTitle"' in html
    assert '<label for="cmd"' in html
    assert html.count('aria-live="polite"') >= 3 and 'role="alert"' in html
    assert 'role="meter"' in html and 'aria-valuemax="10"' in html
    assert "prefers-reduced-motion" in html and "forced-colors" in html and ":focus-visible" in html
    assert 'class="skip"' in html and "Escape" in html
    sizes = [float(x) for x in re.findall(r"font-size:([\d.]+)px", html)]
    sizes += [float(x) for x in re.findall(r"font:(?:\d{3}\s+)?([\d.]+)px", html)]
    assert sizes and min(sizes) >= 14, sorted(sizes)[:3]
