# ADR-001: Monorepo vs Polyrepo

## Status: Accepted

## Context

Kronos spans multiple languages (C++20 for the execution kernel, Python 3.12 for the research layer) and multiple deployment targets (bare-metal trading servers, cloud-based research infrastructure). We needed to decide whether to manage these as separate repositories or as a single monorepo.

The critical constraint is that FlatBuffers schemas are the single source of truth shared between C++ and Python. Any schema change must atomically update both consumers. A polyrepo model forces cross-repo version pinning, coordinated releases, and diamond dependency problems when schemas evolve.

## Options Considered

| Option | Pros | Cons |
|--------|------|------|
| **Monorepo** | Atomic cross-language commits; single CI pipeline validates schema ↔ code coherence; simplified dependency management; single `git bisect` across the stack | Larger clone size; CI must be selective (path-based triggers); access control is coarser |
| **Polyrepo** | Clear ownership boundaries; independent release cadences; fine-grained access control | Schema changes require coordinated multi-repo PRs; version skew risk between C++ and Python consumers; CI integration testing is complex |
| **Monorepo + Git submodules** | Separate repos with shared schema submodule | Submodule update friction; developers forget to sync; CI complexity remains |

## Decision

**Monorepo.** All code — C++ kernel, Python research, schemas, infrastructure, and documentation — lives in a single repository.

Schema changes produce a single commit that updates the `.fbs` files and both generated code targets. CI validates the entire stack on every push. There is zero risk of version skew between research and execution.

## Consequences

**Positive:**
- Schema ↔ code coherence is guaranteed by CI on every commit.
- Developers see the full system context; no "throw it over the wall" between research and execution teams.
- Single `git log` and `git bisect` across the entire stack accelerates debugging.
- Dependency updates (e.g., FlatBuffers compiler version) are applied once.

**Negative:**
- CI pipelines must use path-based filtering to avoid rebuilding the entire stack on every commit.
- Repository size will grow; periodic use of `git gc` and shallow clones for CI may be needed.
- Access control requires branch protection rules rather than repo-level permissions.

## Date: 2026-04-22
