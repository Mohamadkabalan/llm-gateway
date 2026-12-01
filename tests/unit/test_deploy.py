"""The production deploy files: what is exposed, what is pinned, what each service gets."""

import re
from pathlib import Path
from typing import Any

import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"


def _prod() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(
        (DEPLOY / "compose.prod.yaml").read_text(encoding="utf-8")
    )
    return data


def test_only_caddy_publishes_ports() -> None:
    services = _prod()["services"]
    exposed = sorted(name for name, service in services.items() if service.get("ports"))
    assert exposed == ["caddy"]


def test_third_party_images_are_pinned_to_versions() -> None:
    for name, service in _prod()["services"].items():
        image = service["image"]
        if image.startswith("switchboard/"):
            continue
        tag = image.rsplit(":", 1)[-1]
        assert re.search(r"\d+\.\d+", tag), f"{name}: {image} is not pinned to a version"


def test_production_has_no_fake_provider_or_demo_key() -> None:
    text = (DEPLOY / "compose.prod.yaml").read_text(encoding="utf-8")
    assert "fake-provider" not in text
    assert "SWITCHBOARD_DEMO_KEY" not in text


def test_grafana_reads_the_ledger_as_the_read_only_role() -> None:
    services = _prod()["services"]
    assert services["grafana"]["environment"]["POSTGRES_USER"] == "grafana_reader"
    sql = (DEPLOY / "postgres/grafana-reader.sql").read_text(encoding="utf-8")
    grants = re.findall(r"^GRANT SELECT ON (.+) TO grafana_reader;", sql, re.MULTILINE)
    assert grants == ["usage_events, teams"]
    assert "default_transaction_read_only = on" in sql


def test_application_containers_are_hardened() -> None:
    services = _prod()["services"]
    for name in ("gateway", "admin", "admin-ui", "setup"):
        service = services[name]
        assert service.get("read_only") is True, name
        assert service.get("cap_drop") == ["ALL"], name


def test_caddy_routes_only_the_public_api_paths() -> None:
    caddyfile = (DEPLOY / "Caddyfile").read_text(encoding="utf-8")
    assert "@api path /v1/* /health /ready" in caddyfile
    directives = [line for line in caddyfile.splitlines() if not line.strip().startswith("#")]
    assert not any("9100" in line for line in directives)  # metrics stay internal
    assert caddyfile.count("not remote_ip {$SB_ADMIN_ALLOW}") == 2  # admin UI and Grafana
