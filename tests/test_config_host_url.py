"""Host-side tools must reach the backends that .env addresses by compose name."""
from __future__ import annotations

from memnc.config import host_reachable_url


def test_container_keeps_the_compose_name():
    url = "http://host.docker.internal:11434"
    assert host_reachable_url(url, in_container=True) == url


def test_host_maps_the_compose_name_to_loopback():
    assert (
        host_reachable_url("http://host.docker.internal:11434", in_container=False)
        == "http://127.0.0.1:11434"
    )


def test_plain_urls_are_untouched():
    for url in ("http://127.0.0.1:11435", "https://router.huggingface.co/v1"):
        assert host_reachable_url(url, in_container=False) == url
