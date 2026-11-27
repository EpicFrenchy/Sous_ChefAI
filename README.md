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
make console
```

See `CLAUDE.md` for design decisions and `docs/architecture.md` for the data flow.
