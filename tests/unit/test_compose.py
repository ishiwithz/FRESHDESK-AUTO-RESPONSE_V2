from pathlib import Path
from typing import Any

import yaml

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "docker-compose.yml"
compose: dict[str, Any] = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))


def test_project_name() -> None:
    assert compose["name"] == "peopleshr-kb"


def test_postgres_bound_to_localhost() -> None:
    pg = compose["services"]["postgres"]
    assert pg["image"] == "pgvector/pgvector:pg17"
    assert all(str(p).startswith("127.0.0.1:") for p in pg["ports"])


def test_postgres_host_port_defaults_to_5433() -> None:
    """Port 5432 is the machine's PostgreSQL, the real knowledge base (decisions 14, 36)."""
    assert compose["services"]["postgres"]["ports"] == ["127.0.0.1:${POSTGRES_PORT:-5433}:5432"]


def test_app_services_share_one_image() -> None:
    names = ["migrate", "kb-guide-ingestor", "kb-ticket-ingestor"]
    assert {compose["services"][n]["image"] for n in names} == {"peopleshr-kb:latest"}


def test_entrypoints_allow_run_subcommands() -> None:
    s = compose["services"]
    assert (s["migrate"]["entrypoint"], s["migrate"]["command"]) == (
        ["alembic"],
        ["upgrade", "head"],
    )
    assert s["kb-guide-ingestor"]["entrypoint"] == ["python", "-m", "guide_ingestor"]
    assert s["kb-ticket-ingestor"]["entrypoint"] == ["python", "-m", "ticket_ingestor"]
    assert s["kb-guide-ingestor"]["command"] == s["kb-ticket-ingestor"]["command"] == ["serve"]


def test_guides_mounted_read_only() -> None:
    vols = compose["services"]["kb-guide-ingestor"]["volumes"]
    assert "./data/user-guides:/kb/user-guides:ro" in vols
    assert "./data/images:/kb/images" in vols


def test_containers_keep_their_data_paths() -> None:
    env = compose["x-app"]["environment"]
    assert env["GUIDES_DIR"] == "/kb/user-guides" and env["IMAGES_DIR"] == "/kb/images"
    for name in ["migrate", "kb-guide-ingestor", "kb-ticket-ingestor"]:
        assert compose["services"][name]["environment"] == env


def test_ingestors_wait_for_migrate() -> None:
    for n in ["kb-guide-ingestor", "kb-ticket-ingestor"]:
        dep = compose["services"][n]["depends_on"]["migrate"]
        assert dep["condition"] == "service_completed_successfully"


def test_app_services_use_init() -> None:
    for n in ["migrate", "kb-guide-ingestor", "kb-ticket-ingestor"]:
        assert compose["services"][n]["init"] is True


def test_postgres_restarts_with_host() -> None:
    assert compose["services"]["postgres"]["restart"] == "unless-stopped"


def test_postgres_healthcheck_uses_tcp() -> None:
    hc = compose["services"]["postgres"]["healthcheck"]
    assert "-h 127.0.0.1" in " ".join(hc["test"])
    assert hc.get("start_period")


def test_env_variants_excluded_from_image() -> None:
    lines = (COMPOSE_FILE.parent / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ".env.*" in lines and "!.env.example" in lines
