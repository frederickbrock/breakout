//! Campaign progression: a run plays the campaign's galaxies, and each
//! galaxy's levels, in order.
//!
//! [`CurrentLevel`] is the 0-based index of the level in play, counted
//! across galaxies; [`CurrentPlace`] is where that level sits (its galaxy
//! and its place in it) and the galaxy's name, for the HUD. `start_run`
//! resets both to the run's first level: level 1 of the checkpoint galaxy
//! (`crate::progress`). When `ball_movement` sees the last brick
//! go it triggers [`LevelCleared`], and [`on_level_cleared`] decides: after
//! the final galaxy's last level (see `levels::campaign_slot`) it ends the
//! run as won; otherwise it puts up the cards for the next level, stores it
//! in [`LevelTransition`] and enters [`PlayState::LevelClear`], where the
//! game is frozen like `Paused` (physics stops on leaving `Playing`, and
//! every gameplay system gates on `Playing`).
//!
//! The cards: entering a galaxy shows `GALAXY NN // NAME` for
//! [`SECTOR_CARD_SECS`], then every level shows `SECTOR NN // name` (NN is
//! the level within its galaxy) for as long. A run of a loaded campaign
//! opens with its first galaxy's cards over the first board too
//! ([`show_intro_cards`]); the built-in fallback board (no campaign) starts
//! straight away. After the last card, [`advance_after_card`] spawns the next
//! board (none for the intro: `start_run` already did), drops the card and
//! broadcasts [`LevelStarted`], which per-level subsystems (power-ups, the
//! ball's re-anchor) observe; score and lives carry over. The ball speed
//! ramp starts over in each galaxy (`ball::speed_factor`).
//!
//! The dev console can jump to any level ([`jump_to`]): it shows that
//! level's cards the same way (a GALAXY card when the galaxy changes) and its
//! start is flagged `dev`.
//!
//! The card's timer only ticks in `LevelClear`, so pausing during a card
//! freezes it, and resuming returns to the card (`game_state::PausedFrom`).
//! A card is not state-scoped to `LevelClear` (pausing would delete it): it
//! carries [`SectorCard`] and `DespawnOnExit(AppState::InGame)` and is
//! despawned when the next card goes up or the level starts.

use bevy::prelude::*;

use crate::ball::BallSpeed;
use crate::bricks::grid::{spawn_bricks, BoardSize};
use crate::collision::BallCollisionSignals;
use crate::game_state::{AppState, GameOutcome, PlayState};
use crate::levels::{build_board, campaign_slot, CampaignLevels, CampaignSlot, LevelDef, LevelPos};
use crate::menu::heading;
use crate::run::end_run;
use crate::theme;
use crate::tuning::Tuning;

/// How long the sector card stays up between levels.
pub(crate) const SECTOR_CARD_SECS: f32 = 2.0;

/// The 0-based index of the campaign level in play, counted across
/// galaxies.
#[derive(Resource, Default, Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct CurrentLevel(pub(crate) usize);

/// Where the level in play sits: its galaxy and its place in that galaxy,
/// and the galaxy's name. Set with [`CurrentLevel`].
#[derive(Resource, Default, Clone, Debug, PartialEq, Eq)]
pub(crate) struct CurrentPlace {
    pub(crate) pos: LevelPos,
    pub(crate) galaxy: String,
}

impl CurrentPlace {
    pub(crate) fn of(slot: &CampaignSlot) -> Self {
        Self {
            pos: slot.pos,
            galaxy: slot.galaxy.clone(),
        }
    }
}

/// The level in play has no bricks left. Triggered by `ball_movement`;
/// [`on_level_cleared`] decides between the next level and a win.
#[derive(Event)]
pub(crate) struct LevelCleared {
    /// Cleared by a dev action (SkipLevel): the next level's start won't
    /// move the checkpoint.
    pub(crate) dev: bool,
}

/// Per-level reset broadcast: fired by `start_run` for the run's first
/// level (after
/// `RestartGame`) and by [`advance_after_card`] for each later level, after
/// the new board's spawns are queued. Unlike `RestartGame` it keeps score and
/// lives.
#[derive(Event, Clone, Copy, Debug)]
pub(crate) struct LevelStarted {
    pub(crate) index: usize,
    /// Started by a dev console action (jump, skip, rebuild): `progress`
    /// doesn't move the checkpoint for it.
    pub(crate) dev: bool,
}

/// The pending move to the next level while its cards are up.
#[derive(Resource)]
pub(crate) struct LevelTransition {
    /// Times the card on screen.
    pub(crate) timer: Timer,
    /// The index of the level to start.
    pub(crate) next: usize,
    /// That level, its place and galaxy, copied when the previous one was
    /// cleared, so the cards and the spawned board always agree.
    pub(crate) slot: CampaignSlot,
    /// The SECTOR card still to show after the GALAXY card on screen.
    pub(crate) sector_card: Option<String>,
    /// The board is already spawned (the run's intro): only drop the card.
    pub(crate) spawned: bool,
    /// Reached by a dev action: its [`LevelStarted`] carries `dev`.
    pub(crate) dev: bool,
}

/// The root of the between-levels sector card.
#[derive(Component)]
pub(crate) struct SectorCard;

pub struct CampaignPlugin;

impl Plugin for CampaignPlugin {
    fn build(&self, app: &mut App) {
        app.init_resource::<CurrentLevel>()
            .init_resource::<CurrentPlace>()
            .add_observer(on_level_cleared)
            .add_observer(log_level_start)
            .add_systems(
                Update,
                advance_after_card.run_if(
                    in_state(PlayState::LevelClear).and_then(resource_exists::<LevelTransition>),
                ),
            )
            .add_systems(OnEnter(PlayState::Playing), resume_card_if_pending)
            .add_systems(OnExit(AppState::InGame), drop_transition);
    }
}

/// The two-digit sector (or galaxy) number of 0-based `index` ("01" for 0).
pub(crate) fn sector_number(index: usize) -> String {
    format!("{:02}", index + 1)
}

/// The card's text for the level `level` (0-based, within its galaxy):
/// `SECTOR 02 // Second`.
pub(crate) fn sector_card_text(level: usize, name: &str) -> String {
    format!("SECTOR {} // {}", sector_number(level), name)
}

/// The card's text for galaxy `galaxy` (0-based): `GALAXY 01 // MILKY WAY`.
pub(crate) fn galaxy_card_text(galaxy: usize, name: &str) -> String {
    format!(
        "GALAXY {} // {}",
        sector_number(galaxy),
        name.to_uppercase()
    )
}

/// Sets the ball speed for `def` played at campaign position `pos` and
/// spawns its board.
pub(crate) fn spawn_board(
    commands: &mut Commands,
    def: &LevelDef,
    pos: LevelPos,
    ball_speed: &mut BallSpeed,
    tuning: &Tuning,
) {
    *ball_speed = BallSpeed::for_level(def, pos, &tuning.ball);
    let board = build_board(def, &mut rand::rng(), &tuning.bricks);
    spawn_bricks(
        commands,
        &board,
        BoardSize {
            cols: def.cols(),
            rows: def.rows(),
        },
    );
}

/// A centred panel with `text`, over the frozen game.
fn spawn_sector_card(commands: &mut Commands, text: &str) {
    commands.spawn((
        SectorCard,
        DespawnOnExit(AppState::InGame),
        Node {
            width: percent(100),
            height: percent(100),
            align_items: AlignItems::Center,
            justify_content: JustifyContent::Center,
            ..default()
        },
        children![(
            Node {
                padding: UiRect::axes(px(48), px(24)),
                border: UiRect::all(px(3)),
                ..default()
            },
            BackgroundColor(theme::HUD_PLATE),
            BorderColor::all(theme::EMITTER),
            children![heading(text, 48.0)],
        )],
    ));
}

/// How [`show_cards`] shows a level.
#[derive(Clone, Copy)]
struct Cards {
    /// Its board is already up (the run's intro).
    spawned: bool,
    /// Show the GALAXY card before the SECTOR card.
    galaxy_card: bool,
    /// Reached by a dev action: its start is flagged `dev`.
    dev: bool,
}

/// Puts up the cards for the level `slot` at campaign index `next` (a
/// GALAXY card first if `cards.galaxy_card`, then its SECTOR card) and
/// enters [`PlayState::LevelClear`] until they are done.
fn show_cards(
    commands: &mut Commands,
    next_play: &mut NextState<PlayState>,
    next: usize,
    slot: CampaignSlot,
    cards: Cards,
) {
    let sector = sector_card_text(slot.pos.level, &slot.def.name);
    let sector_card = if cards.galaxy_card {
        spawn_sector_card(commands, &galaxy_card_text(slot.pos.galaxy, &slot.galaxy));
        Some(sector)
    } else {
        spawn_sector_card(commands, &sector);
        None
    };
    commands.insert_resource(LevelTransition {
        timer: Timer::from_seconds(SECTOR_CARD_SECS, TimerMode::Once),
        next,
        slot,
        sector_card,
        spawned: cards.spawned,
        dev: cards.dev,
    });
    next_play.set(PlayState::LevelClear);
}

/// The opening cards of a run of a loaded campaign that starts at campaign
/// index `start` (its galaxy's GALAXY and SECTOR cards, over the board
/// `start_run` spawned). Without a campaign the fallback board starts
/// straight away.
pub(crate) fn show_intro_cards(
    commands: &mut Commands,
    next_play: &mut NextState<PlayState>,
    campaign: Option<&CampaignLevels>,
    start: usize,
) {
    if campaign.is_none_or(CampaignLevels::is_empty) {
        return;
    }
    if let Some(slot) = campaign_slot(campaign, start) {
        let galaxy_card = slot.pos.level == 0;
        show_cards(
            commands,
            next_play,
            start,
            slot,
            Cards {
                spawned: true,
                galaxy_card,
                dev: false,
            },
        );
    }
}

/// Ends the run as won after the final galaxy's last level; otherwise shows
/// the next level's cards.
fn on_level_cleared(
    on: On<LevelCleared>,
    mut commands: Commands,
    current: Res<CurrentLevel>,
    campaign: Option<Res<CampaignLevels>>,
    mut next_play: ResMut<NextState<PlayState>>,
    mut next_app: ResMut<NextState<AppState>>,
) {
    let next = current.0 + 1;
    match campaign_slot(campaign.as_deref(), next) {
        None => end_run(&mut commands, &mut next_app, GameOutcome::Won),
        Some(slot) => {
            let galaxy_card = slot.pos.level == 0;
            show_cards(
                &mut commands,
                &mut next_play,
                next,
                slot,
                Cards {
                    spawned: false,
                    galaxy_card,
                    dev: on.dev,
                },
            );
        }
    }
}

/// Dev console jump: puts up the cards for level `to` (a GALAXY card when its
/// galaxy differs from the one in play, `from`, then its SECTOR card) and
/// starts it after them like any level, flagged `dev` so the checkpoint stays
/// put. The caller has already cleared the board and any card. False (nothing
/// done) if `to` isn't in `campaign`.
#[cfg(any(
    test,
    all(feature = "dev", debug_assertions, not(target_arch = "wasm32"))
))]
pub(crate) fn jump_to(
    commands: &mut Commands,
    next_play: &mut NextState<PlayState>,
    campaign: &CampaignLevels,
    from: &CurrentPlace,
    to: LevelPos,
) -> bool {
    if campaign
        .0
        .get(to.galaxy)
        .is_none_or(|g| to.level >= g.levels.len())
    {
        return false;
    }
    let index = campaign.0[..to.galaxy]
        .iter()
        .map(|g| g.levels.len())
        .sum::<usize>()
        + to.level;
    let Some(slot) = campaign_slot(Some(campaign), index) else {
        return false;
    };
    show_cards(
        commands,
        next_play,
        index,
        slot,
        Cards {
            spawned: false,
            galaxy_card: to.galaxy != from.pos.galaxy,
            dev: true,
        },
    );
    true
}

/// Once a card's time is up: swaps a GALAXY card for its SECTOR card, or
/// after the SECTOR card starts the next level (board, ball speed; the
/// intro's board is already up), drops the card, broadcasts
/// [`LevelStarted`] and resumes play. Runs only in
/// [`PlayState::LevelClear`], so the timer stops while paused.
fn advance_after_card(
    mut commands: Commands,
    time: Res<Time>,
    mut transition: ResMut<LevelTransition>,
    (mut current, mut place): (ResMut<CurrentLevel>, ResMut<CurrentPlace>),
    (mut ball_speed, mut signals): (ResMut<BallSpeed>, ResMut<BallCollisionSignals>),
    cards: Query<Entity, With<SectorCard>>,
    (mut next_play, tuning): (ResMut<NextState<PlayState>>, Res<Tuning>),
) {
    if !transition.timer.tick(time.delta()).is_finished() {
        return;
    }
    for card in &cards {
        commands.entity(card).despawn();
    }
    if let Some(text) = transition.sector_card.take() {
        spawn_sector_card(&mut commands, &text);
        transition.timer.reset();
        return;
    }
    commands.remove_resource::<LevelTransition>();
    next_play.set(PlayState::Playing);
    if transition.spawned {
        return;
    }
    current.0 = transition.next;
    *place = CurrentPlace::of(&transition.slot);
    *signals = BallCollisionSignals::default();
    // The bricks are queued before the trigger, so `LevelStarted` observers
    // see the new board.
    spawn_board(
        &mut commands,
        &transition.slot.def,
        transition.slot.pos,
        &mut ball_speed,
        &tuning,
    );
    commands.trigger(LevelStarted {
        index: current.0,
        dev: transition.dev,
    });
}

/// Backstop: if play resumed while a card is still pending (e.g. a pause
/// toggled in the frame the level cleared), go back to the card.
fn resume_card_if_pending(
    transition: Option<Res<LevelTransition>>,
    mut next: ResMut<NextState<PlayState>>,
) {
    if transition.is_some() {
        next.set(PlayState::LevelClear);
    }
}

fn log_level_start(on: On<LevelStarted>, campaign: Option<Res<CampaignLevels>>) {
    if let Some(slot) = campaign_slot(campaign.as_deref(), on.index) {
        info!(
            "galaxy {} ({}) sector {} started",
            sector_number(slot.pos.galaxy),
            slot.galaxy,
            sector_number(slot.pos.level)
        );
    }
}

/// Abandoning a run mid-card leaves nothing pending for the next one.
fn drop_transition(mut commands: Commands) {
    commands.remove_resource::<LevelTransition>();
}

#[cfg(test)]
mod tests;
