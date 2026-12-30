"""Where a peer listens, and the URLs a page on another machine is given."""

from __future__ import annotations

import http.client
import json
import socket
import threading

import pytest

from star_seed.peer import make_peer, start_peer
from star_seed.process import (
    EVERY_ADDRESS,
    LOOPBACK,
    PeerGame,
    PeerServer,
    lan_address,
    lan_addresses,
    listen_host_of,
    ports_in_use,
    url_at,
    views_seen_from,
)
from star_seed.world import WorldSpec, generate_world

VIEWS = [
    {"name": "you", "url": "http://127.0.0.1:8090"},
    {"name": "player-1", "url": "http://127.0.0.1:8091"},
]


@pytest.fixture(scope="module")
def world():
    return generate_world(WorldSpec(7, height=24, sea_level=8))


# region listening


def test_listen_host_is_the_loopback_unless_lan():
    assert listen_host_of(False) == LOOPBACK
    assert listen_host_of(True) == EVERY_ADDRESS


def test_lan_addresses_are_ipv4_and_not_the_loopback():
    addresses = lan_addresses()
    for address in addresses:
        socket.inet_aton(address)  # raises if it isn't one
        assert not address.startswith("127.")
    assert len(set(addresses)) == len(addresses)
    assert lan_address() == (addresses[0] if addresses else LOOPBACK)


def test_ports_in_use_takes_one_port_or_many():
    with socket.socket() as held:
        held.bind((LOOPBACK, 0))
        held.listen()
        port = held.getsockname()[1]
        assert ports_in_use(port) == [port]
        assert ports_in_use([port]) == [port]
    assert ports_in_use([]) == []


# endregion
# region the page's URLs


@pytest.mark.parametrize(
    ("url", "host", "seen"),
    [
        ("http://127.0.0.1:8090", "192.168.1.20", "http://192.168.1.20:8090"),
        ("http://localhost:8091/frames", "mac.local", "http://mac.local:8091/frames"),
        ("http://127.0.0.1", "10.0.0.2", "http://10.0.0.2"),
        ("http://127.0.0.1:8090", "fe80::1", "http://[fe80::1]:8090"),
        ("http://other.local:8090", "192.168.1.20", "http://other.local:8090"),
    ],
)
def test_url_at_swaps_only_a_loopback_host(url, host, seen):
    assert url_at(url, host) == seen


@pytest.mark.parametrize("host_header", [None, "", "127.0.0.1:8090", "localhost:8090"])
def test_views_are_as_they_are_on_this_machine(host_header):
    assert views_seen_from(VIEWS, host_header) == VIEWS


def test_views_are_at_the_host_the_page_reached():
    seen = views_seen_from(VIEWS, "192.168.1.20:8090")
    assert [v["url"] for v in seen] == [
        "http://192.168.1.20:8090",
        "http://192.168.1.20:8091",
    ]
    assert [v["name"] for v in seen] == ["you", "player-1"]
    assert VIEWS[0]["url"] == "http://127.0.0.1:8090"  # not changed in place


def test_views_from_a_malformed_host_are_left_alone():
    assert views_seen_from(VIEWS, ":::") == VIEWS


def test_config_gives_the_views_at_the_requests_host(world, tmp_path):
    peer = make_peer("you", world, flies_ship=True)
    start_peer(peer)
    server = PeerServer((LOOPBACK, 0), PeerGame(peer, [], VIEWS, tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for host, first in [
            (None, "http://127.0.0.1:8090"),
            ("192.168.1.20:8090", "http://192.168.1.20:8090"),
        ]:
            connection = http.client.HTTPConnection(
                LOOPBACK, server.server_address[1], timeout=5
            )
            headers = {"Host": host} if host else {}
            connection.request("GET", "/config", headers=headers)
            config = json.load(connection.getresponse())
            connection.close()
            assert config["name"] == "you"
            assert config["views"][0]["url"] == first
    finally:
        server.shutdown()
        server.server_close()


# endregion
