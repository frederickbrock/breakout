---
name: stack-rust-bevy
description: >
  Coding conventions, code-review checklist and functional-testing recipe for
  Rust game/app projects on Bevy (ECS), incl. Avian physics and wasm/web builds
  via trunk. Load when writing, reviewing or testing Rust code in a repo with
  bevy in Cargo.toml (the coder/reviewer/tester agents load it via
  .claude/workflow.yaml `stacks:`).
---

# Rust / Bevy / wasm

Always check `Cargo.toml` for the exact Bevy/Avian versions — Bevy's API churns
every minor release (e.g. `EventReader`→`MessageReader`, `Trigger`→`On`,
observers, required components). Match what the repo already uses; don't
write from memory of an older release. When unsure, grep `~/.cargo/registry/src`
for the actual signature.

## Coding

- **ECS shape.** Data in components/resources, behaviour in systems. Small
  systems with narrow queries; `Query<&T, With<Marker>>` filters over
  branching inside the loop. Prefer required components / bundles-as-structs
  over long `spawn((...))` tuples repeated in several places.
- **Ordering is explicit.** Any system that reads what another writes in the
  same frame needs `.before/.after` or a `SystemSet`. Cross-module ordering
  goes through a shared ordering-only `SystemSet`, not by interleaving another
  module's systems.
- **Plugins per feature.** Each feature is a `Plugin` that registers its own
  systems, observers, resources and reset logic. Avoid central match
  statements that every feature must edit.
- **Events vs observers.** Know which mechanism a type is dispatched through —
  e.g. Avian collision events (`CollisionStart`/`CollisionEnd`) are triggered
  via observers; a `MessageReader` for them silently receives nothing.
- **Physics (Avian).** Let the engine own motion; if gameplay needs
  invariants (constant speed, clamped angles), enforce them in a system ordered
  after the physics step, and remember physics keeps running when your game
  state says "paused/over" unless you stop it.
- **State resets** are broadcast (an event/observer each subsystem handles),
  not one function reaching into every module.
- **Errors.** No `unwrap()`/`expect()` on things that can legitimately be
  absent at runtime (queries with `single()`, asset handles, window) — use
  `let Ok(..) else { return }` or Bevy's fallible system params. `expect` is
  fine for true invariants with a message.
- **wasm.** Anything native-only (threads, filesystem, C deps, env vars,
  `std::time::Instant`) is gated `#[cfg(not(target_arch = "wasm32"))]`,
  with target-specific deps in `[target.'cfg(...)'.dependencies]`. Keep the
  gate as narrow as possible (a plugin registration, not whole modules).
- `cargo fmt`; `cargo clippy --all-targets -- -D warnings` clean (fix, don't
  `#[allow]`, unless the lint is wrong and you say why).
- Tests: pure logic in plain `#[test]`; ECS behaviour with a minimal
  `App::new()` + `MinimalPlugins`, `app.update()`, then assert on world state.

## Review checklist

Blocking unless noted:

1. **Frame-order bugs** — new system reads data written by another system this
   frame without an ordering constraint; `Update` vs `FixedUpdate` mismatch for
   physics-coupled logic; change-detection (`Changed<T>`) that misses the first
   frame or fires every frame because of a `&mut` access.
2. **Silent no-ops** — wrong event mechanism (reader vs observer), query filter
   that can never match (missing component on spawn), system added to a
   schedule/state that never runs, plugin not added to the `App`.
3. **Entity lifetime** — despawn without cleaning up children/references;
   `commands` effects assumed visible in the same system; stale `Entity` ids
   stored in resources.
4. **Panics** — `single()`/`get()` unwraps, index math, division by zero in
   per-frame code.
5. **Physics invariants** — velocity/transform written directly in a way that
   fights the solver; game-over paths that don't stop bodies.
6. **wasm build breakage** — new dependency or API that doesn't compile to
   `wasm32-unknown-unknown`; unconditional use of native-only crates. Verify
   with `cargo check --target wasm32-unknown-unknown` when deps/cfgs change.
7. **Perf (non-blocking unless per-frame hot)** — allocations or O(n²) queries
   inside per-frame systems; `Query` iteration where a resource/index would do.
8. Clippy/fmt clean; tests cover new behaviour; no stray `dbg!`/`println!`.

## Functional testing

- For Linux desktop QA, use `scripts/native-run.sh --label <issue-id>` with
  `--smoke` for automated startup. On WSLg, respect the X11 workaround in
  `main`. Linux needs these system libraries:
  `libwayland-dev libxkbcommon-dev libx11-dev libasound2-dev libudev-dev`.
  On macOS, launch in the graphical login session with `cargo run`.
- Web: `trunk build` must succeed; `trunk serve` then drive
  `http://localhost:8080` in the browser tool: canvas renders, input works,
  no console panics (`panic` / `RuntimeError: unreachable` in console =
  fail). Screenshot each acceptance criterion.
- Gameplay criteria are usually visual/timing based — describe exactly what
  you did (keys, duration) and what you saw.
