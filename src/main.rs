//! Breakout entry point and app wiring. This file holds no game logic.
//!
//! `main` adds the engine plugins (`DefaultPlugins` with the window and asset
//! settings, Avian's `PhysicsPlugins`, scripting, sprites, levels, the save
//! file, tuning and particles) and then calls [`add_game`], which wires every game module's
//! plugins, resources and core systems into the `App`. The headless tests
//! (`test_support::app()`) call [`add_game`] too, on `MinimalPlugins`; they
//! leave out the plugins that read files (sprites, levels, the save file,
//! tuning).
//!
//! The native window opens at [`WINDOW_START_WIDTH`]×[`WINDOW_START_HEIGHT`]
//! (1280×720) and is resizable; the world scales to fit (see [`crate::view`]).
//! On WSLg, `main` prefers X11 when available to avoid a surface-lost bug
//! with Wayland and the llvmpipe software renderer.

mod ball;
mod bricks;
mod campaign;
mod collision;
mod controls;
mod dev_console;
mod frame;
mod game_state;
mod levels;
mod menu;
#[cfg(not(target_arch = "wasm32"))]
mod native_smoke;
mod paddle;
mod parallax;
mod particles;
mod plate;
mod powerups;
mod progress;
mod run;
mod script_manager;
mod spawner;
mod sprites;
#[cfg(test)]
pub(crate) mod test_support;
mod theme;
mod tuning;
mod tween;
mod view;
mod web_splash;
mod world;

use avian2d::prelude::*;
use ball::{
    ball_movement, follow_paddle, launch_ball, reanchor_ball_on_level_start, record_ball_approach,
    BallSpeed,
};
use bevy::asset::AssetMetaCheck;
use bevy::prelude::*;
use collision::{on_ball_bounce, on_ball_collision, BallCollisionSignals};
use game_state::{AppState, GameStatePlugin, PlayState};
use paddle::{apply_paddle_tuning, paddle_movement, place_paddle_pieces, PaddleMovementSet};
use run::{restart_from_game_over, start_run, update_hud, Lives, Score, STARTING_LIVES};
use world::{setup_level, GAME_SCALE};

/// The native window's opening size; it is resizable and the world scales.
const WINDOW_START_WIDTH: u32 = 1280;
const WINDOW_START_HEIGHT: u32 = 720;

fn main() -> AppExit {
    // Restrict the llvmpipe workaround to WSLg with an available X display.
    #[cfg(target_os = "linux")]
    if std::env::var_os("DISPLAY").is_some_and(|display| !display.is_empty())
        && std::path::Path::new("/mnt/wslg").is_dir()
    {
        // SAFETY: this runs before Bevy starts any threads.
        unsafe {
            std::env::remove_var("WAYLAND_DISPLAY");
            std::env::remove_var("WAYLAND_SOCKET");
        }
    }

    #[cfg(not(target_arch = "wasm32"))]
    let smoke = match native_smoke::NativeSmokePlugin::from_env() {
        Ok(smoke) => smoke,
        Err(error) => {
            eprintln!("native smoke: could not report launch: {error}");
            return AppExit::error();
        }
    };

    let mut app = App::new();
    app.add_plugins(
        DefaultPlugins
            .set(WindowPlugin {
                primary_window: Some(Window {
                    title: window_title(),
                    resolution: (WINDOW_START_WIDTH, WINDOW_START_HEIGHT).into(),
                    resizable: true,
                    // Web only: the canvas follows its parent (the page body,
                    // sized to the viewport by index.html).
                    fit_canvas_to_parent: true,
                    ..default()
                }),
                ..default()
            })
            // No `.meta` files ship with the assets; without this the browser
            // build requests one per asset and trunk's server answers 404.
            .set(AssetPlugin {
                meta_check: AssetMetaCheck::Never,
                ..default()
            }),
    )
    .add_plugins(PhysicsPlugins::default())
    .add_plugins(script_manager::ScriptPlugin)
    .add_plugins(dev_console::DevConsolePlugin)
    .add_plugins(sprites::SpritesPlugin)
    .add_plugins(levels::LevelsPlugin)
    .add_plugins(progress::SaveFilePlugin)
    .add_plugins(tuning::TuningPlugin)
    .add_plugins(particles::ParticlesPlugin)
    .insert_resource(ClearColor(theme::VOID));
    add_game(&mut app);
    #[cfg(not(target_arch = "wasm32"))]
    if let Some(smoke) = smoke {
        app.add_plugins(smoke);
    }
    app.run()
}

/// Env var `scripts/native-run.sh` sets so each agent's window has a unique,
/// targetable title. Native only; the browser has no window title to set.
#[cfg(not(target_arch = "wasm32"))]
const WINDOW_TITLE_ENV: &str = "BREAKOUT_WINDOW_TITLE";

fn window_title() -> String {
    #[cfg(not(target_arch = "wasm32"))]
    let custom = std::env::var(WINDOW_TITLE_ENV).ok();
    #[cfg(target_arch = "wasm32")]
    let custom = None;
    title_or_default(custom)
}

/// The window title: `custom` if set and non-blank, else "Breakout".
fn title_or_default(custom: Option<String>) -> String {
    custom
        .filter(|title| !title.trim().is_empty())
        .unwrap_or_else(|| "Breakout".to_string())
}

/// Everything game-specific, on top of the engine plugins (`DefaultPlugins`,
/// Avian, scripting) that `main` adds. Split out so tests can run the real
/// game logic on a headless `MinimalPlugins` app.
fn add_game(app: &mut App) {
    app.add_plugins((
        GameStatePlugin,
        menu::MenuPlugin,
        controls::ControlsPlugin,
        sprites::SkinPlugin,
        bricks::BricksPlugin,
        particles::VfxPlugin,
        view::ViewPlugin,
        frame::FramePlugin,
        parallax::ParallaxPlugin,
        plate::PlatePlugin,
        web_splash::WebSplashPlugin,
        progress::ProgressPlugin,
        tween::TweenPlugin,
    ))
    .insert_resource(Gravity(Vec2::new(0.0, 0.8 * GAME_SCALE)))
    .init_resource::<ButtonInput<MouseButton>>()
    .init_resource::<Score>()
    .init_resource::<tuning::Tuning>()
    .init_resource::<BallSpeed>()
    .insert_resource(Lives(STARTING_LIVES))
    .init_resource::<run::InfiniteLives>()
    .init_resource::<BallCollisionSignals>()
    .add_observer(on_ball_collision)
    .add_observer(on_ball_bounce)
    .add_observer(reanchor_ball_on_level_start)
    .add_plugins(powerups::PowerUpsPlugin)
    .add_plugins(campaign::CampaignPlugin)
    .add_systems(Startup, setup_level)
    .add_systems(OnEnter(AppState::InGame), start_run)
    .add_systems(
        FixedPostUpdate,
        record_ball_approach.in_set(PhysicsSystems::First),
    )
    .add_systems(
        Update,
        (
            (
                paddle_movement.in_set(PaddleMovementSet),
                ball_movement,
                follow_paddle,
                launch_ball,
            )
                .chain()
                .run_if(in_state(PlayState::Playing)),
            restart_from_game_over.run_if(in_state(AppState::GameOver)),
            update_hud.run_if(in_state(AppState::InGame)),
            place_paddle_pieces,
        )
            .chain(),
    )
    .add_systems(
        Update,
        apply_paddle_tuning.run_if(resource_changed::<tuning::Tuning>),
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_window_title_defaults_to_breakout() {
        assert_eq!(title_or_default(None), "Breakout");
        assert_eq!(title_or_default(Some("  ".into())), "Breakout");
        assert_eq!(
            title_or_default(Some("Breakout [tester@tester sim-rdl.2]".into())),
            "Breakout [tester@tester sim-rdl.2]"
        );
    }
}
