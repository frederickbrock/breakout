//! Debug actions for testing runs quickly: [`DevAction`], triggered by the
//! dev console's Actions section and handled by observers here, outside egui,
//! so headless tests drive them. Compiled only into native dev debug builds
//! (with the console) and into tests.
//!
//! - **SkipLevel** (only while `Playing`): silently despawns every brick (no
//!   score, no drops) and triggers `LevelCleared`, so the campaign shows the
//!   next level's cards, or wins the run after the last level.
//! - **WinRun / LoseRun** (in a run): `end_run` with that outcome.
//! - **SpawnPowerUp(kind)**: a capsule of that kind falling from above the
//!   paddle, collected through the normal pickup.
//! - **SetLives(n)** (at least 1) and **InfiniteLives(on)**: the latter sets
//!   [`InfiniteLives`], so a lost ball costs nothing and the HUD shows `INF`.
//! - **RebuildBoard** (only while `Playing`): respawns the current level's
//!   board with the current `Tuning` and triggers `LevelStarted` for it (the
//!   ball goes back on the paddle, power-up bricks are equipped again,
//!   effects end). The score is kept.
//! - **JumpTo { galaxy, level }** (0-based; in `Playing` or `LevelClear`):
//!   silently clears the board and any card, then shows that level's cards
//!   (GALAXY too if the galaxy changes) and starts it at its ramp speed.
//!   Score and lives are kept.
//!
//! Skip, jump and rebuild flag their level start `dev`, so none of them
//! moves the saved checkpoint.

use crate::ball::BallSpeed;
use crate::bricks::grid::Brick;
use crate::campaign::{
    self, spawn_board, CurrentLevel, CurrentPlace, LevelCleared, LevelStarted, SectorCard,
};
use crate::game_state::{AppState, GameOutcome, PlayState};
use crate::levels::{campaign_slot, CampaignLevels, LevelPos};
use crate::paddle::Paddle;
use crate::powerups::{falling_power_up, PowerUpKind, PowerUpSpawner};
use crate::run::{end_run, InfiniteLives, Lives};
use crate::tuning::Tuning;
use bevy::prelude::*;

/// How far above the paddle a spawned power-up starts falling.
const SPAWN_HEIGHT: f32 = 400.0;

/// One debug action; trigger it with `commands.trigger(DevAction::...)`.
#[derive(Event, Clone, Copy, Debug, PartialEq)]
pub(crate) enum DevAction {
    SkipLevel,
    WinRun,
    LoseRun,
    SpawnPowerUp(PowerUpKind),
    SetLives(i32),
    InfiniteLives(bool),
    RebuildBoard,
    /// Jump to level `level` (0-based) of galaxy `galaxy` (0-based).
    JumpTo {
        galaxy: usize,
        level: usize,
    },
}

pub(crate) struct DevActionsPlugin;

impl Plugin for DevActionsPlugin {
    fn build(&self, app: &mut App) {
        app.add_observer(skip_level)
            .add_observer(end_run_now)
            .add_observer(spawn_power_up)
            .add_observer(set_lives)
            .add_observer(rebuild_board)
            .add_observer(jump_to);
    }
}

fn playing(state: Option<Res<State<PlayState>>>) -> bool {
    state.is_some_and(|s| *s.get() == PlayState::Playing)
}

fn skip_level(
    on: On<DevAction>,
    mut commands: Commands,
    state: Option<Res<State<PlayState>>>,
    bricks: Query<Entity, With<Brick>>,
) {
    if *on != DevAction::SkipLevel || !playing(state) {
        return;
    }
    for brick in &bricks {
        commands.entity(brick).despawn();
    }
    commands.trigger(LevelCleared { dev: true });
}

fn end_run_now(
    on: On<DevAction>,
    mut commands: Commands,
    state: Res<State<AppState>>,
    mut next: ResMut<NextState<AppState>>,
) {
    let outcome = match *on {
        DevAction::WinRun => GameOutcome::Won,
        DevAction::LoseRun => GameOutcome::Lost,
        _ => return,
    };
    if *state.get() == AppState::InGame {
        end_run(&mut commands, &mut next, outcome);
    }
}

fn spawn_power_up(
    on: On<DevAction>,
    mut commands: Commands,
    (spawner, tuning): (Res<PowerUpSpawner>, Res<Tuning>),
    paddle: Query<&Transform, With<Paddle>>,
) {
    let DevAction::SpawnPowerUp(kind) = *on else {
        return;
    };
    let Ok(paddle) = paddle.single() else {
        return;
    };
    let (color, tint) = spawner
        .get(kind)
        .map_or((crate::theme::POWER_UP, Color::WHITE), |def| {
            (def.color, def.tint)
        });
    let at = paddle.translation.truncate() + Vec2::Y * SPAWN_HEIGHT;
    commands.spawn(falling_power_up(
        kind,
        color,
        tint,
        at,
        tuning.powerups.drop_gravity,
    ));
}

fn set_lives(on: On<DevAction>, mut lives: ResMut<Lives>, mut infinite: ResMut<InfiniteLives>) {
    match *on {
        DevAction::SetLives(n) => lives.0 = n.max(1),
        DevAction::InfiniteLives(on) => infinite.0 = on,
        _ => {}
    }
}

fn rebuild_board(
    on: On<DevAction>,
    mut commands: Commands,
    state: Option<Res<State<PlayState>>>,
    (current, campaign): (Res<CurrentLevel>, Option<Res<CampaignLevels>>),
    (mut ball_speed, tuning): (ResMut<BallSpeed>, Res<Tuning>),
    bricks: Query<Entity, With<Brick>>,
) {
    if *on != DevAction::RebuildBoard || !playing(state) {
        return;
    }
    let Some(slot) = campaign_slot(campaign.as_deref(), current.0) else {
        return;
    };
    for brick in &bricks {
        commands.entity(brick).despawn();
    }
    spawn_board(&mut commands, &slot.def, slot.pos, &mut ball_speed, &tuning);
    commands.trigger(LevelStarted {
        index: current.0,
        dev: true,
    });
}

/// What a jump clears: the bricks and any GALAXY / SECTOR card.
type BoardOrCard = Or<(With<Brick>, With<SectorCard>)>;

fn jump_to(
    on: On<DevAction>,
    mut commands: Commands,
    state: Option<Res<State<PlayState>>>,
    (campaign, place): (Option<Res<CampaignLevels>>, Res<CurrentPlace>),
    mut next_play: ResMut<NextState<PlayState>>,
    board: Query<Entity, BoardOrCard>,
) {
    let DevAction::JumpTo { galaxy, level } = *on else {
        return;
    };
    if !state.is_some_and(|s| matches!(s.get(), PlayState::Playing | PlayState::LevelClear)) {
        return;
    }
    let Some(campaign) = campaign.as_deref().filter(|c| !c.is_empty()) else {
        return;
    };
    if campaign
        .0
        .get(galaxy)
        .is_none_or(|g| level >= g.levels.len())
    {
        warn!("dev jump: no level {level} in galaxy {galaxy}");
        return;
    }
    for entity in &board {
        commands.entity(entity).despawn();
    }
    campaign::jump_to(
        &mut commands,
        &mut next_play,
        campaign,
        &place,
        LevelPos { galaxy, level },
    );
}

#[cfg(test)]
mod tests;
