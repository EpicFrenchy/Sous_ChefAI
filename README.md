# Sous Chef AI

Core of a real-time voice cooking assistant: a pure, deterministic dialogue engine that walks a
cook through a recipe step by step, using a kitchen scale, ArUco-tagged containers, a
mixing-detection heuristic, voice commands and parallel timers. Everything runs against software
simulators, so no hardware is needed.

```bash
make setup
```

```bash
make ci
```

```bash
make demo
```

Runs both recipes end to end in the terminal console from scripts. Use `make console` to type commands yourself.

See `CLAUDE.md` for design decisions, `docs/architecture.md` for the data flow, `docs/engine_rules.md` for the dialogue rules, and `PROGRESS.md` for status.
