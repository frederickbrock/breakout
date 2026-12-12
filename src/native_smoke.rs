//! Opt-in desktop smoke check driven by the native launcher.

use std::fs::OpenOptions;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use bevy::prelude::*;

use crate::campaign::LevelStarted;
use crate::game_state::AppState;
use crate::menu::{ButtonActivated, StartButton};
use crate::web_splash::SplashHandOver;

pub(crate) struct NativeSmokePlugin(PathBuf);

impl NativeSmokePlugin {
    pub(crate) fn from_env() -> io::Result<Option<Self>> {
        let Some(path) = std::env::var_os("BREAKOUT_NATIVE_SMOKE").map(PathBuf::from) else {
            return Ok(None);
        };
        record(&path, "launch")?;
        Ok(Some(Self(path)))
    }
}

impl Plugin for NativeSmokePlugin {
    fn build(&self, app: &mut App) {
        app.insert_resource(Progress(self.0.clone()))
            .add_systems(Update, start_run.run_if(in_state(AppState::MainMenu)))
            .add_observer(finish);
    }
}

#[derive(Resource)]
struct Progress(PathBuf);

fn record(path: &Path, milestone: &str) -> io::Result<()> {
    let mut file = OpenOptions::new().create(true).append(true).open(path)?;
    writeln!(file, "{milestone}")
}

fn start_run(
    mut commands: Commands,
    mut exit: MessageWriter<AppExit>,
    handover: Res<SplashHandOver>,
    progress: Res<Progress>,
    start: Query<Entity, With<StartButton>>,
) {
    if !handover.done {
        return;
    }
    let Ok(entity) = start.single() else {
        return;
    };
    match record(&progress.0, "menu") {
        Ok(()) => commands.trigger(ButtonActivated { entity }),
        Err(error) => {
            eprintln!("native smoke: could not report menu: {error}");
            exit.write(AppExit::error());
        }
    }
}

fn finish(_: On<LevelStarted>, progress: Res<Progress>, mut exit: MessageWriter<AppExit>) {
    let status = match record(&progress.0, "level") {
        Ok(()) => AppExit::Success,
        Err(error) => {
            eprintln!("native smoke: could not report level: {error}");
            AppExit::error()
        }
    };
    exit.write(status);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_support::{app_state, launch_with};

    #[test]
    fn smoke_waits_for_the_menu_and_exits_after_the_normal_start_action() {
        let progress = std::env::temp_dir().join(format!("sim-smoke-test-{}", std::process::id()));
        let mut app = launch_with(|app| {
            app.add_plugins(NativeSmokePlugin(progress.clone()));
        });
        let state_before_handover = app_state(&app);
        let exit_before_handover = app.should_exit();

        app.world_mut().resource_mut::<SplashHandOver>().done = true;
        app.update();
        app.update();

        let milestones = std::fs::read_to_string(&progress).unwrap();
        std::fs::remove_file(progress).unwrap();

        assert_eq!(state_before_handover, AppState::MainMenu);
        assert_eq!(exit_before_handover, None);
        assert_eq!(app_state(&app), AppState::InGame);
        assert_eq!(milestones, "menu\nlevel\n");
        assert_eq!(app.should_exit(), Some(AppExit::Success));
    }
}
