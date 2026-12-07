//! Saved progress: the galaxy checkpoint, the game's first saved data.
//!
//! [`Checkpoint`] is the highest galaxy the player has **entered** (reaching
//! a galaxy's first level means every earlier galaxy was cleared), by name,
//! so reordering the manifest doesn't break a save; `None` is the first
//! galaxy. `start_run` begins every run (Start and Play again) at level 1 of
//! that galaxy ([`start_index`]); an unknown name plays from the first
//! galaxy. [`save_on_galaxy_entry`] raises and saves it when a run enters a
//! later galaxy's first level; winning leaves it at the last galaxy. The
//! Settings screen's "Reset progress" calls [`reset_progress`]. Dev console
//! moves (jump, skip level, rebuild) never change it.
//!
//! Storage sits behind [`SaveBackend`] in the [`ProgressStore`] resource,
//! holding `progress.ron`'s text (`(galaxy: Some("Andromeda"))`).
//! [`ProgressPlugin`] (in `add_game`) defaults to an in-memory
//! [`MemoryStore`], so the headless tests never touch the disk;
//! [`SaveFilePlugin`] (registered from `main()` only) puts in the platform
//! store: natively `<data dir>/breakout/progress.ron` (the `directories`
//! crate), on the web `localStorage["progress"]`. The checkpoint is read once
//! at startup; a missing save means the first galaxy, and an unreadable or
//! corrupt one does too, with a warning. Nothing here ever panics on bad data.

use std::sync::{Arc, Mutex};

use bevy::prelude::*;
use serde::{Deserialize, Serialize};

use crate::campaign::LevelStarted;
use crate::levels::{campaign_slot, CampaignLevels};

/// Where the save text lives. `read` gives `Ok(None)` when nothing was ever
/// saved.
pub(crate) trait SaveBackend: Send + Sync + 'static {
    fn read(&self) -> Result<Option<String>, String>;
    fn write(&self, text: &str) -> Result<(), String>;
}

/// The save store in use. Defaults to an empty [`MemoryStore`].
#[derive(Resource)]
pub(crate) struct ProgressStore(pub(crate) Box<dyn SaveBackend>);

impl Default for ProgressStore {
    fn default() -> Self {
        Self(Box::new(MemoryStore::default()))
    }
}

/// A save held in memory; clones share it (tests keep one to inspect).
#[derive(Clone, Default)]
pub(crate) struct MemoryStore(pub(crate) Arc<Mutex<Option<String>>>);

impl SaveBackend for MemoryStore {
    fn read(&self) -> Result<Option<String>, String> {
        self.0
            .lock()
            .map(|text| text.clone())
            .map_err(|e| e.to_string())
    }

    fn write(&self, text: &str) -> Result<(), String> {
        let mut saved = self.0.lock().map_err(|e| e.to_string())?;
        *saved = Some(text.to_string());
        Ok(())
    }
}

/// The highest galaxy entered, by name; `None` is the first galaxy.
#[derive(Resource, Default, Clone, Debug, PartialEq, Eq)]
pub(crate) struct Checkpoint {
    pub(crate) galaxy: Option<String>,
}

/// The save file's shape.
#[derive(Serialize, Deserialize, Default, Debug, PartialEq)]
#[serde(default)]
struct SavedProgress {
    galaxy: Option<String>,
}

/// The checkpoint stored as `text`; corrupt text is an error.
fn parse_progress(text: &str) -> Result<Checkpoint, String> {
    ron::from_str::<SavedProgress>(text)
        .map(|saved| Checkpoint {
            galaxy: saved.galaxy,
        })
        .map_err(|e| e.to_string())
}

/// `checkpoint` as save text.
fn progress_text(checkpoint: &Checkpoint) -> String {
    let saved = SavedProgress {
        galaxy: checkpoint.galaxy.clone(),
    };
    ron::to_string(&saved).unwrap_or_else(|_| "()".into())
}

/// Reads the checkpoint from `store`: the first galaxy if nothing is saved,
/// or (with a warning) if the save can't be read or parsed.
pub(crate) fn load_checkpoint(store: &ProgressStore) -> Checkpoint {
    match store.0.read() {
        Ok(None) => Checkpoint::default(),
        Ok(Some(text)) => parse_progress(&text).unwrap_or_else(|e| {
            warn!("saved progress is corrupt ({e}); starting from the first galaxy");
            Checkpoint::default()
        }),
        Err(e) => {
            warn!("can't read saved progress ({e}); starting from the first galaxy");
            Checkpoint::default()
        }
    }
}

/// Writes `checkpoint` to `store`, warning if that fails.
pub(crate) fn save_checkpoint(store: &ProgressStore, checkpoint: &Checkpoint) {
    if let Err(e) = store.0.write(&progress_text(checkpoint)) {
        warn!("can't save progress: {e}");
    }
}

/// The checkpoint galaxy's index in `campaign`; `None` if it isn't there.
fn galaxy_index(checkpoint: &Checkpoint, campaign: &CampaignLevels) -> Option<usize> {
    let name = checkpoint.galaxy.as_deref()?;
    campaign.0.iter().position(|g| g.name == name)
}

/// The campaign index a run starts at: level 1 of the checkpoint galaxy, or
/// 0 (the first galaxy, with a warning if the saved name is unknown).
pub(crate) fn start_index(checkpoint: &Checkpoint, campaign: Option<&CampaignLevels>) -> usize {
    let Some(campaign) = campaign.filter(|c| !c.is_empty()) else {
        return 0;
    };
    let Some(name) = checkpoint.galaxy.as_deref() else {
        return 0;
    };
    match galaxy_index(checkpoint, campaign) {
        Some(galaxy) => campaign.0[..galaxy].iter().map(|g| g.levels.len()).sum(),
        None => {
            warn!("saved galaxy '{name}' isn't in the campaign; starting from the first galaxy");
            0
        }
    }
}

/// When a level that opens a galaxy starts, and that galaxy is further than
/// the checkpoint, makes it the checkpoint and saves it. Only campaign play
/// moves it (not the built-in fallback board). A dev console move
/// (`LevelStarted.dev`: jump, skip, rebuild) never moves it.
fn save_on_galaxy_entry(
    on: On<LevelStarted>,
    campaign: Option<Res<CampaignLevels>>,
    mut checkpoint: ResMut<Checkpoint>,
    store: Res<ProgressStore>,
) {
    if on.dev {
        return;
    }
    let Some(campaign) = campaign.as_deref().filter(|c| !c.is_empty()) else {
        return;
    };
    let Some(slot) = campaign_slot(Some(campaign), on.index) else {
        return;
    };
    if slot.pos.level != 0 {
        return;
    }
    // The first galaxy is where every run starts anyway: nothing to record.
    let reached = galaxy_index(&checkpoint, campaign);
    if slot.pos.galaxy == 0 || reached.is_some_and(|r| slot.pos.galaxy <= r) {
        return;
    }
    info!("checkpoint: galaxy '{}'", slot.galaxy);
    checkpoint.galaxy = Some(slot.galaxy);
    save_checkpoint(&store, &checkpoint);
}

/// Sets the checkpoint back to the first galaxy and saves that.
pub(crate) fn reset_progress(checkpoint: &mut Checkpoint, store: &ProgressStore) {
    *checkpoint = Checkpoint::default();
    save_checkpoint(store, checkpoint);
}

fn load_at_startup(mut commands: Commands, store: Res<ProgressStore>) {
    commands.insert_resource(load_checkpoint(&store));
}

/// The checkpoint, its store (in-memory unless [`SaveFilePlugin`] put in
/// the platform's) and the save on entering a galaxy.
pub struct ProgressPlugin;

impl Plugin for ProgressPlugin {
    fn build(&self, app: &mut App) {
        app.init_resource::<ProgressStore>()
            .init_resource::<Checkpoint>()
            .add_systems(Startup, load_at_startup)
            .add_observer(save_on_galaxy_entry);
    }
}

/// Puts in the platform's save store: the save file natively, localStorage
/// on the web. Registered from `main()` only, before `add_game`.
pub struct SaveFilePlugin;

impl Plugin for SaveFilePlugin {
    fn build(&self, app: &mut App) {
        app.insert_resource(ProgressStore(platform::store()));
    }
}

#[cfg(not(target_arch = "wasm32"))]
mod platform {
    use std::path::PathBuf;

    use super::SaveBackend;

    /// `<data dir>/breakout/progress.ron`.
    struct FileStore(Option<PathBuf>);

    pub(super) fn store() -> Box<dyn SaveBackend> {
        let path = directories::ProjectDirs::from("", "", "breakout")
            .map(|dirs| dirs.data_dir().join("progress.ron"));
        if path.is_none() {
            bevy::log::warn!("no data directory for saved progress; progress won't be kept");
        }
        Box::new(FileStore(path))
    }

    impl SaveBackend for FileStore {
        fn read(&self) -> Result<Option<String>, String> {
            let Some(path) = &self.0 else {
                return Ok(None);
            };
            match std::fs::read_to_string(path) {
                Ok(text) => Ok(Some(text)),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
                Err(e) => Err(format!("{}: {e}", path.display())),
            }
        }

        fn write(&self, text: &str) -> Result<(), String> {
            let Some(path) = &self.0 else {
                return Err("no data directory".into());
            };
            if let Some(dir) = path.parent() {
                std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
            }
            std::fs::write(path, text).map_err(|e| format!("{}: {e}", path.display()))
        }
    }
}

#[cfg(target_arch = "wasm32")]
mod platform {
    use super::SaveBackend;

    /// The localStorage key.
    const KEY: &str = "progress";

    /// `window.localStorage["progress"]`.
    struct LocalStore;

    pub(super) fn store() -> Box<dyn SaveBackend> {
        Box::new(LocalStore)
    }

    fn storage() -> Result<web_sys::Storage, String> {
        web_sys::window()
            .ok_or("no window")?
            .local_storage()
            .map_err(|e| format!("{e:?}"))?
            .ok_or_else(|| "no localStorage".to_string())
    }

    impl SaveBackend for LocalStore {
        fn read(&self) -> Result<Option<String>, String> {
            storage()?.get_item(KEY).map_err(|e| format!("{e:?}"))
        }

        fn write(&self, text: &str) -> Result<(), String> {
            storage()?.set_item(KEY, text).map_err(|e| format!("{e:?}"))
        }
    }
}

#[cfg(test)]
mod tests;
