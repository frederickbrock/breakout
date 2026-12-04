//! The asset side of levels: [`LevelLoader`] (`.level` files into
//! [`LevelDef`]), [`CampaignLoader`] (`campaign.txt` into [`Campaign`], its
//! galaxies of level files) and [`LevelsPlugin`], which loads the campaign
//! at startup, loads every level it lists and keeps [`CampaignLevels`] (the
//! playable levels, grouped in their galaxies) in step with those assets.
//! A manifest problem (an empty galaxy, a level before any `galaxy:` line,
//! a nameless galaxy) is logged as a warning with its line and never fails
//! the load.
//!
//! A loader error (a [`LevelError`](super::parse::LevelError)) is logged by
//! Bevy as "Failed to load asset '<path>' ...: line L, column C: ...", and
//! [`sync_campaign_levels`] then leaves that level out of [`CampaignLevels`]
//! (skipped, with a warning); a galaxy left with no playable level is
//! skipped too, and with no playable level at all it removes the resource
//! so runs play the built-in random board. Natively, saving a level
//! file reloads it (Bevy's `file_watcher`) and the new version applies the
//! next time that level starts.

use bevy::asset::io::Reader;
use bevy::asset::{AssetLoadFailedEvent, AssetLoader, LoadContext};
use bevy::platform::collections::HashSet;
use bevy::prelude::*;

use super::{
    parse_campaign, parse_level, Campaign, CampaignLevels, GalaxyDef, LevelDef, DEFAULT_GALAXY_NAME,
};

/// The campaign manifest, relative to `assets/`.
const CAMPAIGN_PATH: &str = "levels/campaign.txt";
/// Where the manifest's level file names live, relative to `assets/`.
const LEVELS_DIR: &str = "levels";

/// Loads `.level` files with [`parse_level`]. A file without `name:` is named
/// after its file stem.
#[derive(Default, TypePath)]
pub struct LevelLoader;

impl AssetLoader for LevelLoader {
    type Asset = LevelDef;
    type Settings = ();
    type Error = BevyError;

    async fn load(
        &self,
        reader: &mut dyn Reader,
        _settings: &(),
        load_context: &mut LoadContext<'_>,
    ) -> Result<LevelDef, BevyError> {
        let mut bytes = Vec::new();
        reader.read_to_end(&mut bytes).await?;
        let mut def = parse_level(std::str::from_utf8(&bytes)?)?;
        if def.name.is_empty() {
            def.name = load_context
                .path()
                .path()
                .file_stem()
                .map(|stem| stem.to_string_lossy().into_owned())
                .unwrap_or_default();
        }
        Ok(def)
    }

    fn extensions(&self) -> &[&str] {
        &["level"]
    }
}

/// Loads the campaign manifest with [`parse_campaign`], warning about each
/// [`CampaignIssue`](super::CampaignIssue) (it never fails on them). Bevy
/// matches the extension after the file name's first dot, so `campaign.txt`
/// is claimed as `txt` (no other plugin here loads `txt`).
#[derive(Default, TypePath)]
pub struct CampaignLoader;

impl AssetLoader for CampaignLoader {
    type Asset = Campaign;
    type Settings = ();
    type Error = BevyError;

    async fn load(
        &self,
        reader: &mut dyn Reader,
        _settings: &(),
        load_context: &mut LoadContext<'_>,
    ) -> Result<Campaign, BevyError> {
        let mut bytes = Vec::new();
        reader.read_to_end(&mut bytes).await?;
        let campaign = parse_campaign(std::str::from_utf8(&bytes)?);
        let path = load_context.path().path().display().to_string();
        for issue in &campaign.issues {
            warn!("{path}: {issue}");
        }
        Ok(campaign)
    }

    fn extensions(&self) -> &[&str] {
        &["txt"]
    }
}

/// One galaxy of the campaign: its name and how many of
/// [`LevelHandles::levels`] (in order) are its levels.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct GalaxySlot {
    pub(crate) name: String,
    pub(crate) len: usize,
}

/// The campaign, the levels it lists (in order, galaxy by galaxy), how they
/// group into galaxies and the ones whose last load failed.
#[derive(Resource, Default)]
pub(crate) struct LevelHandles {
    pub(crate) campaign: Handle<Campaign>,
    pub(crate) levels: Vec<Handle<LevelDef>>,
    /// Consecutive runs of `levels`, one per galaxy. Empty: every level is
    /// in one galaxy named [`DEFAULT_GALAXY_NAME`].
    pub(crate) galaxies: Vec<GalaxySlot>,
    pub(crate) failed: HashSet<AssetId<LevelDef>>,
}

/// Loads levels from files. Registered from `main()` only, so the headless
/// tests never read `assets/`. Its `Update` systems are deliberately not
/// gated on the game state: they only keep [`CampaignLevels`] current, and
/// the run reads a level only when it starts it, so a change never lands
/// mid-board.
pub struct LevelsPlugin;

impl Plugin for LevelsPlugin {
    fn build(&self, app: &mut App) {
        app.init_asset::<LevelDef>()
            .init_asset::<Campaign>()
            .register_asset_loader(LevelLoader)
            .register_asset_loader(CampaignLoader)
            .init_resource::<LevelHandles>()
            .add_systems(Startup, load_campaign)
            .add_systems(Update, (follow_campaign, sync_campaign_levels).chain());
    }
}

fn load_campaign(server: Res<AssetServer>, mut handles: ResMut<LevelHandles>) {
    handles.campaign = server.load(CAMPAIGN_PATH);
}

/// When the campaign loads or changes, loads every level it lists.
pub(crate) fn follow_campaign(
    mut events: MessageReader<AssetEvent<Campaign>>,
    campaigns: Res<Assets<Campaign>>,
    server: Res<AssetServer>,
    mut handles: ResMut<LevelHandles>,
) {
    let campaign = handles.campaign.id();
    let touched = events
        .read()
        .filter(|event| event.is_loaded_with_dependencies(campaign) || event.is_modified(campaign))
        .count()
        > 0;
    if !touched {
        return;
    }
    let (wanted, galaxies): (Vec<Handle<LevelDef>>, Vec<GalaxySlot>) = campaigns
        .get(campaign)
        .map(|c| {
            let wanted = c
                .files()
                .map(|file| server.load(format!("{LEVELS_DIR}/{file}")))
                .collect();
            let galaxies = c
                .galaxies
                .iter()
                .map(|g| GalaxySlot {
                    name: g.name.clone(),
                    len: g.levels.len(),
                })
                .collect();
            (wanted, galaxies)
        })
        .unwrap_or_default();
    if wanted.is_empty() {
        warn!("{CAMPAIGN_PATH} lists no levels; playing the built-in random board");
    }
    if handles.levels != wanted || handles.galaxies != galaxies {
        handles.levels = wanted;
        handles.galaxies = galaxies;
    }
}

/// Rebuilds [`CampaignLevels`] from the campaign's levels, grouped in their
/// galaxies, whenever one loads, reloads or fails, or the campaign lists
/// different levels. A level that failed to load is skipped, and so is a
/// galaxy left with none; with none playable the resource is removed, so
/// runs fall back to the random board. While a listed level is
/// still loading the resource is left alone, so a half-loaded campaign never
/// starts at the wrong level.
pub(crate) fn sync_campaign_levels(
    mut commands: Commands,
    mut handles: ResMut<LevelHandles>,
    levels: Res<Assets<LevelDef>>,
    mut events: MessageReader<AssetEvent<LevelDef>>,
    mut failed: MessageReader<AssetLoadFailedEvent<LevelDef>>,
) {
    let changed = handles.is_changed();
    // Editing the failed set is bookkeeping, not a change of campaign.
    let handles = handles.bypass_change_detection();
    let tracked: HashSet<AssetId<LevelDef>> = handles.levels.iter().map(Handle::id).collect();
    let mut touched = false;
    for event in events.read() {
        let id = match *event {
            AssetEvent::LoadedWithDependencies { id } | AssetEvent::Modified { id } => id,
            _ => continue,
        };
        if tracked.contains(&id) {
            // A later valid save sends `Modified` again and restores the level.
            handles.failed.remove(&id);
            touched = true;
        }
    }
    // A failure wins over any earlier load in the same frame.
    for failure in failed.read().filter(|f| tracked.contains(&f.id)) {
        warn!("{}: skipping this level", failure.path);
        handles.failed.insert(failure.id);
        touched = true;
    }
    if !touched && !changed {
        return;
    }
    handles.failed.retain(|id| tracked.contains(id));
    let loading = handles
        .levels
        .iter()
        .any(|h| !levels.contains(h.id()) && !handles.failed.contains(&h.id()));
    if loading {
        return;
    }
    let slots = if handles.galaxies.is_empty() {
        vec![GalaxySlot {
            name: DEFAULT_GALAXY_NAME.into(),
            len: handles.levels.len(),
        }]
    } else {
        handles.galaxies.clone()
    };
    let mut rest = handles.levels.as_slice();
    let mut galaxies = Vec::new();
    for slot in slots {
        let (own, after) = rest.split_at(slot.len.min(rest.len()));
        rest = after;
        let playable: Vec<LevelDef> = own
            .iter()
            .filter(|h| !handles.failed.contains(&h.id()))
            .filter_map(|h| levels.get(h.id()).cloned())
            .collect();
        if playable.is_empty() {
            if !own.is_empty() {
                warn!("galaxy '{}' has no playable level; skipping it", slot.name);
            }
            continue;
        }
        galaxies.push(GalaxyDef {
            name: slot.name,
            levels: playable,
        });
    }
    let campaign = CampaignLevels(galaxies);
    if campaign.is_empty() {
        commands.remove_resource::<CampaignLevels>();
    } else {
        info!(
            "campaign ready: {} level(s) in {} galaxy(ies)",
            campaign.len(),
            campaign.0.len()
        );
        commands.insert_resource(campaign);
    }
}

#[cfg(test)]
mod tests;
