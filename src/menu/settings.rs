//! Settings screen: the paddle-control toggle, "Reset progress" (with a
//! Yes/No confirmation that swaps the screen's content in place) and Back
//! (or Esc) to the main menu. Control settings are session-only; the reset
//! saves the galaxy checkpoint back to the first galaxy
//! ([`crate::progress::reset_progress`]).

use super::{go_to, heading, menu_button, menu_list, menu_screen, ButtonActivated};
use crate::controls::ControlSettings;
use crate::game_state::AppState;
use crate::progress::{reset_progress, Checkpoint, ProgressStore};
use bevy::prelude::*;

pub struct SettingsPlugin;

impl Plugin for SettingsPlugin {
    fn build(&self, app: &mut App) {
        app.add_systems(OnEnter(AppState::Settings), spawn_settings)
            .add_systems(Update, esc_goes_back.run_if(in_state(AppState::Settings)));
    }
}

/// The root of whichever Settings content is on screen (the settings or the
/// reset confirmation).
#[derive(Component)]
struct SettingsRoot;

fn spawn_settings(mut commands: Commands, settings: Res<ControlSettings>) {
    spawn_settings_list(&mut commands, &settings);
}

fn spawn_settings_list(commands: &mut Commands, settings: &ControlSettings) {
    commands
        .spawn((SettingsRoot, menu_screen(AppState::Settings)))
        .with_children(|screen| {
            screen.spawn(heading("Settings", 56.0));
            screen.spawn(menu_list()).with_children(|list| {
                list.spawn(menu_button(settings.paddle.label()))
                    .observe(toggle_paddle_control);
                list.spawn(menu_button("Reset progress"))
                    .observe(ask_to_reset);
                list.spawn(menu_button("Back"))
                    .observe(go_to(AppState::MainMenu));
            });
        });
}

/// Swaps the settings for the "Reset progress?" question; No comes first,
/// so it has the focus.
fn ask_to_reset(
    _on: On<ButtonActivated>,
    mut commands: Commands,
    roots: Query<Entity, With<SettingsRoot>>,
) {
    for root in &roots {
        commands.entity(root).despawn();
    }
    commands
        .spawn((SettingsRoot, menu_screen(AppState::Settings)))
        .with_children(|screen| {
            screen.spawn(heading("Reset progress?", 48.0));
            screen.spawn(heading("Start will begin at the first galaxy again.", 24.0));
            screen.spawn(menu_list()).with_children(|list| {
                list.spawn(menu_button("No")).observe(back_to_settings);
                list.spawn(menu_button("Yes")).observe(confirm_reset);
            });
        });
}

fn confirm_reset(
    _on: On<ButtonActivated>,
    mut commands: Commands,
    (mut checkpoint, store): (ResMut<Checkpoint>, Res<ProgressStore>),
    settings: Res<ControlSettings>,
    roots: Query<Entity, With<SettingsRoot>>,
) {
    reset_progress(&mut checkpoint, &store);
    info!("progress reset to the first galaxy");
    show_settings(&mut commands, &settings, &roots);
}

fn back_to_settings(
    _on: On<ButtonActivated>,
    mut commands: Commands,
    settings: Res<ControlSettings>,
    roots: Query<Entity, With<SettingsRoot>>,
) {
    show_settings(&mut commands, &settings, &roots);
}

/// Replaces whatever Settings content is up with the settings list.
fn show_settings(
    commands: &mut Commands,
    settings: &ControlSettings,
    roots: &Query<Entity, With<SettingsRoot>>,
) {
    for root in roots {
        commands.entity(root).despawn();
    }
    spawn_settings_list(commands, settings);
}

/// Flips Mouse/Keyboard and relabels the button that was activated.
fn toggle_paddle_control(
    on: On<ButtonActivated>,
    mut settings: ResMut<ControlSettings>,
    children: Query<&Children>,
    mut texts: Query<&mut Text>,
) {
    settings.paddle = settings.paddle.toggled();
    let label = children
        .get(on.entity)
        .ok()
        .and_then(|children| children.first().copied());
    if let Some(mut text) = label.and_then(|label| texts.get_mut(label).ok()) {
        text.0 = settings.paddle.label().to_string();
    }
}

fn esc_goes_back(keyboard: Res<ButtonInput<KeyCode>>, mut next: ResMut<NextState<AppState>>) {
    if keyboard.just_pressed(KeyCode::Escape) {
        next.set(AppState::MainMenu);
    }
}
