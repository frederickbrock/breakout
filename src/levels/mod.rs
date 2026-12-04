//! Levels as data: the run's board comes from a level file instead of being
//! hard-coded.
//!
//! [`LevelDef`] is format-independent: the `.level` text grid parsed by
//! [`parse_level`] is the first format, and a later JSON or HTTP loader will
//! produce the same model. A `.level` file has optional `name:`,
//! `speed_factor:` and `powerups:` keys, an optional `legend:` that adds or
//! overrides symbols, and a `grid:` of 1-10 equal rows of 1-10 symbols
//! (`C` ceramic, `T` titanium, `G` tungsten, `X`/`B`/`D` explosive
//! charge/breach/demolition, `R` regen, `S` shield, `P` reactor, `?` random,
//! `.` empty). The full reference is `docs/levels.md`.
//!
//! The campaign manifest `assets/levels/campaign.txt` lists the level files
//! in order (the web build can't list directories), grouped into galaxies by
//! `galaxy: <Name>` lines ([`parse_campaign`]; a manifest without one is a
//! single galaxy named [`DEFAULT_GALAXY_NAME`]). A run plays the galaxies'
//! levels in that order and clearing the final galaxy's last one wins (see
//! `crate::campaign`). [`LevelsPlugin`] loads both as assets and keeps
//! [`CampaignLevels`] (every playable level, in its galaxy) current. It is
//! registered from `main()`, not `add_game`, so the headless tests never
//! read files: they insert [`CampaignLevels`] directly.
//!
//! `start_run` reads level 0 through [`campaign_slot`] (the level, its
//! [`LevelPos`] and galaxy name) fresh every run and resolves it with
//! [`build_board`]; each later level is read when the run reaches it. With
//! no campaign (not loaded yet, every level invalid, or in tests) the run
//! plays [`LevelDef::fallback`], the built-in random 7x10 board with 6
//! reactors, as its only level. Hot reload (native) therefore applies at the
//! next run or when the run reaches the edited level, never mid-board. An
//! invalid file is logged by Bevy with the file, line and column, and that
//! level is skipped; a manifest problem ([`CampaignIssue`]) is logged with
//! its line and never stops the campaign.

mod board;
mod loader;
mod parse;

pub(crate) use board::build_board;
pub(crate) use loader::LevelsPlugin;
pub use parse::CampaignIssue;
pub(crate) use parse::{parse_campaign, parse_level};

use bevy::prelude::*;
use serde::{Deserialize, Serialize};

use crate::bricks::{BrickClass, BOARD_COLS, BOARD_ROWS, REACTOR_BRICKS};

/// Most rows a level's grid may have.
pub(crate) const MAX_ROWS: usize = 10;
/// Most columns a level's grid may have: a full row is the default board's
/// width, which sizes the bricks.
pub(crate) const MAX_COLS: usize = BOARD_COLS;

const _: () = assert!(MAX_COLS == 10);

/// What a grid cell holds: a fixed class, or a weighted-random one (`?`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum ClassSpec {
    Fixed(BrickClass),
    Random,
}

/// One brick of a level, before `?` and `powerups:` are resolved.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct CellDef {
    pub class: ClassSpec,
    /// Overrides the class's `max_hits()`.
    pub hits: Option<u8>,
    /// This brick drops a power-up when broken (reactors always do).
    pub powerup: bool,
}

/// A level, independent of the file format it came from.
#[derive(Asset, TypePath, Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct LevelDef {
    pub name: String,
    /// `speed_factor: F`: the ball's speed is 400 x F world units/s. `None`
    /// uses the galaxy's ramp, `ball::speed_factor` (by default 1.8 = 720
    /// for a galaxy's first level, +0.125 a level, +0.1 a galaxy, capped at
    /// 2.5; set in `Tuning.ball`).
    pub speed_factor: Option<f32>,
    /// `powerups: N`: this many random bricks become power-up bricks.
    pub extra_powerups: usize,
    /// Rows top to bottom, all the same width; `None` is an empty cell.
    pub grid: Vec<Vec<Option<CellDef>>>,
}

impl LevelDef {
    /// Columns in every row.
    pub fn cols(&self) -> usize {
        self.grid.first().map_or(0, Vec::len)
    }

    /// Rows in the grid, empty rows included.
    pub fn rows(&self) -> usize {
        self.grid.len()
    }

    /// The built-in random board: 7x10 of `?`, `powerups: 6`, the default
    /// speed. A run plays it when no campaign level is valid.
    pub fn fallback() -> Self {
        let random = CellDef {
            class: ClassSpec::Random,
            hits: None,
            powerup: false,
        };
        Self {
            name: "Random".into(),
            speed_factor: None,
            extra_powerups: REACTOR_BRICKS,
            grid: vec![vec![Some(random); BOARD_COLS]; BOARD_ROWS],
        }
    }
}

/// The galaxy a manifest without any `galaxy:` line plays as, and the
/// galaxy of the built-in fallback board.
pub const DEFAULT_GALAXY_NAME: &str = "Campaign";

/// One `galaxy:` section of the manifest: its name and level file names, in
/// play order.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct CampaignGalaxy {
    pub name: String,
    pub levels: Vec<String>,
}

/// The campaign manifest (`campaign.txt`): its galaxies (none empty), in
/// play order, and the problems found while reading it.
#[derive(Asset, TypePath, Clone, Debug, PartialEq, Default)]
pub struct Campaign {
    pub galaxies: Vec<CampaignGalaxy>,
    pub issues: Vec<CampaignIssue>,
}

impl Campaign {
    /// Every level file, galaxy by galaxy, in play order.
    pub fn files(&self) -> impl Iterator<Item = &str> {
        self.galaxies
            .iter()
            .flat_map(|g| g.levels.iter().map(String::as_str))
    }
}

/// A galaxy of playable levels.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct GalaxyDef {
    pub(crate) name: String,
    pub(crate) levels: Vec<LevelDef>,
}

/// Where a level sits in the campaign: its galaxy and its place in that
/// galaxy, both 0-based.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct LevelPos {
    pub(crate) galaxy: usize,
    pub(crate) level: usize,
}

/// Every playable campaign level, grouped in galaxies, in play order (no
/// galaxy is empty). Kept current by [`LevelsPlugin`]; tests insert it
/// directly. Absent or empty: the built-in [`LevelDef::fallback`] is the
/// only level. A run counts levels across galaxies with one 0-based index.
#[derive(Resource, Clone, Debug, PartialEq)]
pub(crate) struct CampaignLevels(pub(crate) Vec<GalaxyDef>);

impl CampaignLevels {
    /// `levels` as one galaxy named [`DEFAULT_GALAXY_NAME`] (none if empty).
    #[cfg(test)]
    pub(crate) fn single(levels: Vec<LevelDef>) -> Self {
        if levels.is_empty() {
            return Self(Vec::new());
        }
        Self(vec![GalaxyDef {
            name: DEFAULT_GALAXY_NAME.into(),
            levels,
        }])
    }

    /// Every level, galaxy by galaxy.
    #[cfg(test)]
    pub(crate) fn levels(&self) -> impl Iterator<Item = &LevelDef> {
        self.0.iter().flat_map(|g| g.levels.iter())
    }

    /// Levels in the whole campaign.
    pub(crate) fn len(&self) -> usize {
        self.0.iter().map(|g| g.levels.len()).sum()
    }

    pub(crate) fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// The galaxy and in-galaxy position of the level at campaign `index`;
    /// `None` past the last.
    pub(crate) fn locate(&self, index: usize) -> Option<LevelPos> {
        let mut first = 0;
        for (galaxy, def) in self.0.iter().enumerate() {
            if index < first + def.levels.len() {
                return Some(LevelPos {
                    galaxy,
                    level: index - first,
                });
            }
            first += def.levels.len();
        }
        None
    }
}

/// A campaign level ready to play: the level, where it sits and its
/// galaxy's name.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct CampaignSlot {
    pub(crate) def: LevelDef,
    pub(crate) pos: LevelPos,
    pub(crate) galaxy: String,
}

/// The campaign's level at 0-based `index` (counted across galaxies); with
/// no (or an empty) campaign, [`LevelDef::fallback`] in galaxy
/// [`DEFAULT_GALAXY_NAME`] is the only level. `None` past the last.
pub(crate) fn campaign_slot(
    campaign: Option<&CampaignLevels>,
    index: usize,
) -> Option<CampaignSlot> {
    match campaign {
        Some(c) if !c.is_empty() => {
            let pos = c.locate(index)?;
            let galaxy = c.0.get(pos.galaxy)?;
            Some(CampaignSlot {
                def: galaxy.levels.get(pos.level)?.clone(),
                pos,
                galaxy: galaxy.name.clone(),
            })
        }
        _ => (index == 0).then(|| CampaignSlot {
            def: LevelDef::fallback(),
            pos: LevelPos::default(),
            galaxy: DEFAULT_GALAXY_NAME.into(),
        }),
    }
}

#[cfg(test)]
mod tests;
