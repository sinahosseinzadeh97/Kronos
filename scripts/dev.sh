#!/usr/bin/env bash
# =============================================================================
# scripts/dev.sh — Kronos docker-compose wrapper
#
# Usage:
#   ./scripts/dev.sh up
#   ./scripts/dev.sh down
#   ./scripts/dev.sh restart
#   ./scripts/dev.sh logs [service]
#   ./scripts/dev.sh ps
#
# Why this exists:
#   docker-compose.yml uses :? syntax for required variables, which is
#   evaluated even during `docker compose down`. This wrapper ensures the
#   .env file is always loaded via --env-file, so teardown never fails with
#   "required variable ... is missing a value".
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
DOCKER_DIR="${REPO_ROOT}/infra/docker"
ENV_FILE="${DOCKER_DIR}/.env"
ENV_EXAMPLE="${DOCKER_DIR}/.env.example"
COMPOSE_FILE="${DOCKER_DIR}/docker-compose.yml"

# ── Guard: ensure .env exists ─────────────────────────────────────────────────
if [[ ! -f "${ENV_FILE}" ]]; then
  echo ""
  echo "  ┌─────────────────────────────────────────────────────────────┐"
  echo "  │  Kronos: infra/docker/.env not found                       │"
  echo "  │                                                             │"
  echo "  │  A template has been copied from .env.example.             │"
  echo "  │  Open infra/docker/.env and set your passwords, then       │"
  echo "  │  re-run this script.                                       │"
  echo "  └─────────────────────────────────────────────────────────────┘"
  echo ""
  cp "${ENV_EXAMPLE}" "${ENV_FILE}"
  echo "  Copied: infra/docker/.env.example → infra/docker/.env"
  echo ""
  exit 1
fi

# ── Resolve command ───────────────────────────────────────────────────────────
CMD="${1:-}"

case "${CMD}" in
  up)
    echo "[dev.sh] Starting Kronos services (detached)..."
    cd "${DOCKER_DIR}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d
    ;;

  down)
    echo "[dev.sh] Stopping Kronos services..."
    cd "${DOCKER_DIR}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" down
    ;;

  restart)
    echo "[dev.sh] Restarting Kronos services..."
    cd "${DOCKER_DIR}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" down
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d
    ;;

  logs)
    SERVICE="${2:-}"
    cd "${DOCKER_DIR}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" logs -f ${SERVICE}
    ;;

  ps)
    cd "${DOCKER_DIR}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" ps
    ;;

  reset)
    echo "[dev.sh] Removing all Kronos containers and volumes..."
    cd "${DOCKER_DIR}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" down -v
    echo "All volumes deleted. Run ./scripts/dev.sh up to reinitialize."
    ;;
  *)
    echo "Usage: $(basename "$0") {up|down|restart|logs [service]|ps|reset}"
    echo ""
    echo "  up       — Start all services in detached mode"
    echo "  down     — Stop and remove containers"
    echo "  restart  — down then up"
    echo "  logs     — Follow logs (optionally for a single service)"
    echo "  ps       — Show container status"
    echo "  reset    — Remove all containers AND volumes (force schema re-init)"
    exit 1
    ;;
esac
