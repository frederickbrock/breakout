//! A run: starting it, ending it, and its score, lives and HUD.
//!
//! [`start_run`] (on entering `AppState::InGame`, i.e. first launch and every
//! restart) resets [`Score`] and [`Lives`] (to `Tuning.ball.lives`), sets the
//! `BallSpeed` and builds the board from the campaign's first level
//! ([`CampaignLevels`] via [`campaign_slot`], else the built-in random
//! board, read fresh each run so an edited level applies at the next Start),
//! resets `CurrentLevel` / `CurrentPlace` to it, spawns the run's ball,
//! paddle, bricks and HUD (all scoped to the run), broadcasts
//! [`RestartGame`] then `LevelStarted` for level 0 (every other subsystem
//! with state to reset observes those instead of being reset from here),
//! and puts up the campaign's opening GALAXY / SECTOR cards
//! (`campaign::show_intro_cards`). [`end_run`] inserts the `GameOutcome`
//! and switches to `GameOver`; [`restart_from_game_over`] makes R a shortcut
//! for Play again.
//!
//! The HUD is two blocks in the left side panel at [`HUD_X`]: an uppercase
//! `SCORE\n` / `LIVES\n` label line, with the value in a `TextSpan` child
//! (the [`ScoreText`] / [`LivesText`] markers sit on the span), and a
//! `SECTOR\n` block (two-digit sector number within the galaxy,
//! [`SectorText`]) at the top of the right panel at [`HUD_RIGHT_X`], with the
//! power-up capsules below it. A third left-panel block, `GALAXY\n`, shows
//! the galaxy's name ([`GalaxyText`]) in a smaller font, wrapped to the
//! block's width ([`galaxy_text_rect`]).
//! [`update_hud`] keeps the values current. Each block sits on a dark backing plate
//! ([`crate::plate`], sized by [`hud_plate_rect`] to fit a
//! [`HUD_MAX_DIGITS`]-digit value) that comes and goes with the HUD.

use avian2d::prelude::*;
use bevy::prelude::*;
use bevy::sprite::Anchor;
use bevy::text::TextBounds;

use crate::ball::{anchor_position, anchored, Ball, BallApproach, BallLook, BallSpeed, BALL_SIZE};
use crate::campaign::{
    sector_number, show_intro_cards, spawn_board, CurrentLevel, CurrentPlace, LevelStarted,
};
use crate::collision::BallCollisionSignals;
use crate::game_state::{AppState, GameOutcome, PlayState};
use crate::levels::{campaign_slot, CampaignLevels, LevelDef};
use crate::paddle::{paddle_field, prong, Paddle, PADDLE_HEIGHT, PADDLE_MARGIN_BOTTOM};
use crate::plate::{BackingPlate, PLATE_PADDING, PLATE_Z};
use crate::progress::{start_index, Checkpoint};
use crate::theme;
use crate::tuning::Tuning;
use crate::world::{GAME_SCALE, PLAYFIELD_HEIGHT, PLAYFIELD_WIDTH, WORLD_WIDTH};

/// Lives at the start of every run, including the first.
pub(crate) const STARTING_LIVES: i32 = 3;
pub(crate) const HUD_FONT_SIZE: f32 = 24.0 * GAME_SCALE;
/// Inset of the HUD from the world's left and top edges.
pub(crate) const HUD_MARGIN: f32 = 30.0;
/// Vertical distance between the tops of the SCORE and LIVES blocks.
pub(crate) const HUD_BLOCK_SPACING: f32 = 120.0;
/// Left edge of the HUD text, in the left side panel.
pub(crate) const HUD_X: f32 = -WORLD_WIDTH / 2.0 + HUD_MARGIN;
/// Left edge of the right-panel HUD (the SECTOR block), level with the
/// capsules.
pub(crate) const HUD_RIGHT_X: f32 = PLAYFIELD_WIDTH / 2.0 + HUD_MARGIN;
/// The HUD font's advance per character (the default FiraMono: 0.6 em) and
/// its line height (Bevy's default 1.2 em).
const HUD_CHAR_WIDTH: f32 = HUD_FONT_SIZE * 0.6;
const HUD_LINE_HEIGHT: f32 = HUD_FONT_SIZE * 1.2;
/// The widest value a HUD block's plate is sized for (a 6-digit score), so
/// the plate doesn't change as the value grows.
pub(crate) const HUD_MAX_DIGITS: usize = 6;
/// Characters in the longest HUD label (`SECTOR`; `SCORE` and `LIVES` are 5).
const HUD_LABEL_CHARS: usize = 6;

#[derive(Component)]
pub(crate) struct ScoreText;

#[derive(Component)]
pub(crate) struct LivesText;

/// The sector number's span in the right-panel HUD block.
#[derive(Component)]
pub(crate) struct SectorText;

/// The galaxy name's span in the left-panel GALAXY block.
#[derive(Component)]
pub(crate) struct GalaxyText;

/// The galaxy name's font size: half the HUD's, so a long name wraps to at
/// most [`HUD_GALAXY_LINES`] lines in the block's width.
pub(crate) const HUD_GALAXY_FONT_SIZE: f32 = HUD_FONT_SIZE * 0.5;
/// Lines the GALAXY block keeps room for (`LARGE / MAGELLANIC / CLOUD`).
pub(crate) const HUD_GALAXY_LINES: usize = 3;

#[derive(Resource, Default)]
pub(crate) struct Score(pub(crate) i32);

#[derive(Resource, Default)]
pub(crate) struct Lives(pub(crate) i32);

/// A dev switch (the dev console's *Infinite lives*): while on, a lost ball
/// costs no life and the HUD shows `INF`. Always off outside dev builds.
#[derive(Resource, Default)]
pub(crate) struct InfiniteLives(pub(crate) bool);

/// The HUD's lives value; the default font has no `∞` glyph, so `INF`.
pub(crate) fn lives_label(lives: i32, infinite: bool) -> String {
    if infinite {
        "INF".into()
    } else {
        lives.to_string()
    }
}

/// Broadcast at the start of every run (entering [`AppState::InGame`]). Each
/// subsystem that has its own state to reset (currently just power-ups)
/// registers an observer on this instead of `start_run` reaching into every
/// subsystem by hand — a future obstacles or brick-respawn subsystem resets
/// itself the same way, with no changes needed here.
#[derive(Event)]
pub(crate) struct RestartGame;

/// Starts a fresh run: resets the counters this module owns and
/// [`CurrentLevel`] to the first level, spawns the run's entities and the
/// first level's board (via [`campaign_slot`]: [`LevelDef::fallback`] when
/// there is no campaign; all scoped to [`AppState::InGame`], so leaving the
/// run despawns them), broadcasts [`RestartGame`] and
/// [`LevelStarted`]` { index: 0 }` for every other subsystem, then shows the
/// opening cards (a loaded campaign only).
pub(crate) fn start_run(
    mut commands: Commands,
    (mut score, mut lives): (ResMut<Score>, ResMut<Lives>),
    (mut current, mut place): (ResMut<CurrentLevel>, ResMut<CurrentPlace>),
    mut signals: ResMut<BallCollisionSignals>,
    ball_look: Res<BallLook>,
    (campaign, checkpoint): (Option<Res<CampaignLevels>>, Res<Checkpoint>),
    (mut ball_speed, tuning, mut next_play): (
        ResMut<BallSpeed>,
        Res<Tuning>,
        ResMut<NextState<PlayState>>,
    ),
) {
    score.0 = 0;
    lives.0 = tuning.ball.lives;
    let start = start_index(&checkpoint, campaign.as_deref());
    current.0 = start;
    *signals = BallCollisionSignals::default();
    let slot = campaign_slot(campaign.as_deref(), start);
    *place = slot.as_ref().map(CurrentPlace::of).unwrap_or_default();
    let pos = slot.as_ref().map(|s| s.pos).unwrap_or_default();
    let mut def = slot.map_or_else(LevelDef::fallback, |s| s.def);
    if campaign.as_deref().is_none_or(|c| c.is_empty()) {
        // The built-in random board: its power-up count is tunable.
        def.extra_powerups = tuning.bricks.reactor_bricks;
    }
    spawn_run_entities(&mut commands, &ball_look, &tuning);
    spawn_board(&mut commands, &def, pos, &mut ball_speed, &tuning);
    commands.trigger(RestartGame);
    commands.trigger(LevelStarted {
        index: start,
        dev: false,
    });
    show_intro_cards(&mut commands, &mut next_play, campaign.as_deref(), start);
}

/// The run's paddle (sized and weighted from `tuning`), ball and HUD (the
/// board is spawned separately, per level).
pub(crate) fn spawn_run_entities(commands: &mut Commands, ball_look: &BallLook, tuning: &Tuning) {
    let paddle = &tuning.paddle;
    let paddle_start = Vec3::new(
        0.0,
        -PLAYFIELD_HEIGHT / 2.0 + PADDLE_HEIGHT / 2.0 + PADDLE_MARGIN_BOTTOM,
        0.0,
    );
    commands.spawn((
        DespawnOnExit(AppState::InGame),
        // No sprite of its own: it's drawn by its three children.
        Visibility::default(),
        Transform::from_translation(paddle_start),
        RigidBody::Dynamic,
        Collider::rectangle(paddle.width, PADDLE_HEIGHT),
        Mass(paddle.mass),
        LockedAxes::new().lock_translation_y().lock_rotation(),
        LinearDamping(paddle.linear_damping),
        Restitution::ZERO,
        ConstantForce(Vec2::ZERO),
        Paddle {
            width: paddle.width,
        },
        children![prong(-1.0), paddle_field(), prong(1.0)],
    ));

    commands.spawn((
        Mesh2d(ball_look.mesh.clone()),
        MeshMaterial2d(ball_look.material.clone()),
        Transform::from_translation(anchor_position(paddle_start)),
        RigidBody::Dynamic,
        Collider::circle(BALL_SIZE / 2.0),
        LinearVelocity::ZERO,
        anchored(),
        LockedAxes::ROTATION_LOCKED,
        Restitution::new(1.0),
        Friction::ZERO,
        CollisionEventsEnabled,
        Ball,
        BallApproach::default(),
        DespawnOnExit(AppState::InGame),
    ));

    spawn_hud_line(
        commands,
        "SCORE\n",
        "0",
        HUD_X,
        PLAYFIELD_HEIGHT / 2.0 - HUD_MARGIN,
        ScoreText,
    );
    spawn_hud_line(
        commands,
        "LIVES\n",
        &tuning.ball.lives.to_string(),
        HUD_X,
        PLAYFIELD_HEIGHT / 2.0 - HUD_MARGIN - HUD_BLOCK_SPACING,
        LivesText,
    );
    spawn_hud_line(
        commands,
        "SECTOR\n",
        &sector_number(0),
        HUD_RIGHT_X,
        PLAYFIELD_HEIGHT / 2.0 - HUD_MARGIN,
        SectorText,
    );
    spawn_galaxy_block(
        commands,
        HUD_X,
        PLAYFIELD_HEIGHT / 2.0 - HUD_MARGIN - 2.0 * HUD_BLOCK_SPACING,
    );
}

/// The text area of the GALAXY block whose top-left is at (`x`, `y`): the
/// label line and [`HUD_GALAXY_LINES`] lines of the name, as wide as the
/// other blocks.
pub(crate) fn galaxy_text_rect(x: f32, y: f32) -> Rect {
    let width = hud_text_rect(x, y).width();
    let height = HUD_LINE_HEIGHT + HUD_GALAXY_LINES as f32 * HUD_GALAXY_FONT_SIZE * 1.2;
    Rect::new(x, y - height, x + width, y)
}

/// The GALAXY block: the label like [`spawn_hud_line`]'s, the galaxy's name
/// ([`GalaxyText`], written by [`update_hud`]) in the smaller
/// [`HUD_GALAXY_FONT_SIZE`], wrapped to [`galaxy_text_rect`]'s width, on a
/// backing plate.
fn spawn_galaxy_block(commands: &mut Commands, x: f32, y: f32) {
    let text = galaxy_text_rect(x, y);
    commands.spawn((
        DespawnOnExit(AppState::InGame),
        Text2d::new("GALAXY\n"),
        TextFont {
            font_size: FontSize::Px(HUD_FONT_SIZE),
            ..default()
        },
        TextColor(theme::LABEL),
        TextBounds::new_horizontal(text.width()),
        Anchor::TOP_LEFT,
        Transform::from_xyz(x, y, 1.0),
        children![(
            TextSpan::new(""),
            TextFont {
                font_size: FontSize::Px(HUD_GALAXY_FONT_SIZE),
                ..default()
            },
            TextColor(theme::INK),
            GalaxyText,
        )],
    ));
    let plate = text.inflate(PLATE_PADDING);
    commands.spawn((
        DespawnOnExit(AppState::InGame),
        BackingPlate { size: plate.size() },
        Transform::from_translation(plate.center().extend(PLATE_Z)),
    ));
}

/// The text area of the HUD block whose top-left is at (`x`, `y`): the
/// label line and the value line, as wide as the wider of the label and a
/// [`HUD_MAX_DIGITS`]-digit value.
pub(crate) fn hud_text_rect(x: f32, y: f32) -> Rect {
    let chars = HUD_LABEL_CHARS.max(HUD_MAX_DIGITS) as f32;
    let size = Vec2::new(chars * HUD_CHAR_WIDTH, 2.0 * HUD_LINE_HEIGHT);
    Rect::new(x, y - size.y, x + size.x, y)
}

/// The backing plate of the HUD block at (`x`, `y`): its text area plus
/// padding.
pub(crate) fn hud_plate_rect(x: f32, y: f32) -> Rect {
    hud_text_rect(x, y).inflate(PLATE_PADDING)
}

/// A HUD block in a side panel: an uppercase label line in the label colour
/// with the value span in ink on the line below, on a dark backing plate
/// ([`hud_plate_rect`]). Top-left anchored at (`x`, `y`). `marker` goes on
/// the value span, which [`update_hud`] writes.
pub(crate) fn spawn_hud_line(
    commands: &mut Commands,
    label: &str,
    value: &str,
    x: f32,
    y: f32,
    marker: impl Component,
) {
    let font = TextFont {
        font_size: FontSize::Px(HUD_FONT_SIZE),
        ..default()
    };
    commands.spawn((
        DespawnOnExit(AppState::InGame),
        Text2d::new(label),
        font.clone(),
        TextColor(theme::LABEL),
        Anchor::TOP_LEFT,
        Transform::from_xyz(x, y, 1.0),
        children![(TextSpan::new(value), font, TextColor(theme::INK), marker)],
    ));
    let plate = hud_plate_rect(x, y);
    commands.spawn((
        DespawnOnExit(AppState::InGame),
        BackingPlate { size: plate.size() },
        Transform::from_translation(plate.center().extend(PLATE_Z)),
    ));
}

pub(crate) fn end_run(
    commands: &mut Commands,
    next_state: &mut NextState<AppState>,
    outcome: GameOutcome,
) {
    commands.insert_resource(outcome);
    next_state.set(AppState::GameOver);
}

/// R on the game-over/win screen starts a new run (a shortcut for its Play
/// again button); entering
/// [`AppState::InGame`] runs [`start_run`], which does the actual resetting.
pub(crate) fn restart_from_game_over(
    keyboard: Res<ButtonInput<KeyCode>>,
    mut next_state: ResMut<NextState<AppState>>,
) {
    if keyboard.just_pressed(KeyCode::KeyR) {
        next_state.set(AppState::InGame);
    }
}

/// The HUD value span marked `M` (and not the other three markers, so the
/// four mutable queries are disjoint).
type HudSpan<M, A, B, C> = (With<M>, Without<A>, Without<B>, Without<C>);

pub(crate) fn update_hud(
    (score, lives, place): (Res<Score>, Res<Lives>, Res<CurrentPlace>),
    infinite: Res<InfiniteLives>,
    mut score_text: Query<&mut TextSpan, HudSpan<ScoreText, LivesText, SectorText, GalaxyText>>,
    mut lives_text: Query<&mut TextSpan, HudSpan<LivesText, ScoreText, SectorText, GalaxyText>>,
    mut sector_text: Query<&mut TextSpan, HudSpan<SectorText, ScoreText, LivesText, GalaxyText>>,
    mut galaxy_text: Query<&mut TextSpan, HudSpan<GalaxyText, ScoreText, LivesText, SectorText>>,
) {
    if let Ok(mut text) = score_text.single_mut() {
        text.0 = score.0.to_string();
    }
    if let Ok(mut text) = lives_text.single_mut() {
        text.0 = lives_label(lives.0, infinite.0);
    }
    if let Ok(mut text) = sector_text.single_mut() {
        let sector = sector_number(place.pos.level);
        if text.0 != sector {
            text.0 = sector;
        }
    }
    if let Ok(mut text) = galaxy_text.single_mut() {
        if place.is_changed() || text.0.is_empty() {
            let galaxy = place.galaxy.to_uppercase();
            if text.0 != galaxy {
                text.0 = galaxy;
            }
        }
    }
}

#[cfg(test)]
mod tests;
