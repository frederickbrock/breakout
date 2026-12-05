//! Settings screen: the paddle-control and "Reduce motion" toggles,
//! "Reset progress" (with a
//! Yes/No confirmation that swaps the screen's content in place) and Back
//! (or Esc) to the main menu. Both toggles are session-only; the reset
//! saves the galaxy checkpoint back to the first galaxy
//! ([`crate::progress::reset_progress`]).

use super::{go_to, heading, menu_button, menu_list, menu_screen, ButtonActivated};
use crate::controls::ControlSettings;
use crate::game_state::AppState;
use crate::progress::{reset_progress, Checkpoint, ProgressStore};
use crate::tween::ReducedMotion;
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

fn spawn_settings(
    mut commands: Commands,
    settings: Res<ControlSettings>,
    reduced: Res<ReducedMotion>,
) {
    spawn_settings_list(&mut commands, &settings, *reduced);
}

fn spawn_settings_list(
    commands: &mut Commands,
    settings: &ControlSettings,
    reduced: ReducedMotion,
) {
    commands
        .spawn((SettingsRoot, menu_screen(AppState::Settings)))
        .with_children(|screen| {
            screen.spawn(heading("Settings", 56.0));
            screen.spawn(menu_list()).with_children(|list| {
                list.spawn(menu_button(settings.paddle.label()))
                    .observe(toggle_paddle_control);
                list.spawn(menu_button(reduced.label()))
                    .observe(toggle_reduced_motion);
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
    (settings, reduced): (Res<ControlSettings>, Res<ReducedMotion>),
    roots: Query<Entity, With<SettingsRoot>>,
) {
    reset_progress(&mut checkpoint, &store);
    info!("progress reset to the first galaxy");
    show_settings(&mut commands, &settings, *reduced, &roots);
}

fn back_to_settings(
    _on: On<ButtonActivated>,
    mut commands: Commands,
    (settings, reduced): (Res<ControlSettings>, Res<ReducedMotion>),
    roots: Query<Entity, With<SettingsRoot>>,
) {
    show_settings(&mut commands, &settings, *reduced, &roots);
}

/// Replaces whatever Settings content is up with the settings list.
fn show_settings(
    commands: &mut Commands,
    settings: &ControlSettings,
    reduced: ReducedMotion,
    roots: &Query<Entity, With<SettingsRoot>>,
) {
    for root in roots {
        commands.entity(root).despawn();
    }
    spawn_settings_list(commands, settings, reduced);
}

/// Flips Mouse/Keyboard and relabels the button that was activated.
fn toggle_paddle_control(
    on: On<ButtonActivated>,
    mut settings: ResMut<ControlSettings>,
    children: Query<&Children>,
    texts: Query<&mut Text>,
) {
    settings.paddle = settings.paddle.toggled();
    relabel(on.entity, settings.paddle.label(), &children, texts);
}

/// Flips Reduce motion On/Off and relabels the button that was activated.
fn toggle_reduced_motion(
    on: On<ButtonActivated>,
    mut reduced: ResMut<ReducedMotion>,
    children: Query<&Children>,
    texts: Query<&mut Text>,
) {
    reduced.0 = !reduced.0;
    relabel(on.entity, reduced.label(), &children, texts);
}

/// Sets the text of `button`'s label (its first child).
fn relabel(button: Entity, label: &str, children: &Query<&Children>, mut texts: Query<&mut Text>) {
    let text = children
        .get(button)
        .ok()
        .and_then(|children| children.first().copied());
    if let Some(mut text) = text.and_then(|text| texts.get_mut(text).ok()) {
        text.0 = label.to_string();
    }
}

fn esc_goes_back(keyboard: Res<ButtonInput<KeyCode>>, mut next: ResMut<NextState<AppState>>) {
    if keyboard.just_pressed(KeyCode::Escape) {
        next.set(AppState::MainMenu);
    }
}
