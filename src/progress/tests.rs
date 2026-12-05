use super::*;
use crate::ball::{Anchored, Ball};
use crate::bricks::grid::Brick;
use crate::campaign::{CurrentLevel, SectorCard};
use crate::game_state::{AppState, GameOutcome, PlayState};
use crate::levels::{parse_level, GalaxyDef, LevelDef};
use crate::menu::test_helpers::{button_labels, focused_label, press, texts};
use crate::run::{Lives, Score};
use crate::test_support::*;

fn level(text: &str) -> LevelDef {
    parse_level(text).unwrap_or_else(|e| panic!("{e}"))
}

/// Milky Way (2 levels), Andromeda (1), Triangulum (2): one brick each.
fn campaign() -> CampaignLevels {
    let galaxy = |name: &str, levels: &[&str]| GalaxyDef {
        name: name.into(),
        levels: levels
            .iter()
            .map(|n| level(&format!("name: {n}\ngrid:\nC")))
            .collect(),
    };
    CampaignLevels(vec![
        galaxy("Milky Way", &["Mercury", "Mars"]),
        galaxy("Andromeda", &["Vesper"]),
        galaxy("Triangulum", &["Ash", "Glasswater"]),
    ])
}

/// A fresh app on the main menu with `campaign` and `save` (the store's
/// text, if any) in a memory store the test keeps.
fn launch_saved(save: Option<&str>) -> (App, MemoryStore) {
    let store = MemoryStore::default();
    *store.0.lock().unwrap() = save.map(String::from);
    let backend = store.clone();
    let app = launch_with(move |app| {
        app.insert_resource(ProgressStore(Box::new(backend)))
            .insert_resource(campaign());
    });
    (app, store)
}

fn saved(store: &MemoryStore) -> Option<String> {
    store.0.lock().unwrap().clone()
}

fn checkpoint(app: &App) -> Option<String> {
    app.world().resource::<Checkpoint>().galaxy.clone()
}

/// The card on screen.
fn card(app: &mut App) -> String {
    texts(app)
        .into_iter()
        .find(|t| t.starts_with("GALAXY ") || t.starts_with("SECTOR "))
        .unwrap_or_else(|| panic!("no card"))
}

/// Main menu → Start: returns the opening GALAXY card's text, then waits out
/// the cards.
fn start(app: &mut App) -> String {
    press(app, "Start");
    app.update();
    let galaxy = card(app);
    skip_cards(app);
    galaxy
}

/// Serves if needed, breaks every brick and, unless that won the run, waits
/// out the next cards.
fn clear_level(app: &mut App) {
    if count::<(With<Ball>, With<Anchored>)>(app) > 0 {
        tap(app, KeyCode::Space);
    }
    while let Some(&brick) = bricks(app).first() {
        hit(app, brick);
    }
    app.update();
    app.update();
    if app_state(app) == AppState::InGame {
        skip_cards(app);
    }
}

fn lose(app: &mut App) {
    app.world_mut().resource_mut::<Lives>().0 = 1;
    if count::<(With<Ball>, With<Anchored>)>(app) > 0 {
        tap(app, KeyCode::Space);
    }
    move_ball_below_screen(app);
    app.update();
    app.update();
    assert_eq!(app_state(app), AppState::GameOver);
}

#[test]
fn entering_galaxy_3_saves_triangulum_and_play_again_starts_there_fresh() {
    let (mut app, store) = launch_saved(None);
    assert_eq!(start(&mut app), "GALAXY 01 // MILKY WAY");
    assert_eq!(saved(&store), None, "the first galaxy needs no save");
    clear_level(&mut app); // Mars
    clear_level(&mut app); // Andromeda
    assert_eq!(saved(&store), Some(r#"(galaxy:Some("Andromeda"))"#.into()));
    clear_level(&mut app); // Triangulum 1
    assert_eq!(checkpoint(&app).as_deref(), Some("Triangulum"));
    assert_eq!(saved(&store), Some(r#"(galaxy:Some("Triangulum"))"#.into()));

    app.world_mut().resource_mut::<Score>().0 = 999;
    lose(&mut app);
    press(&mut app, "Play again");
    app.update();
    assert_eq!(card(&mut app), "GALAXY 03 // TRIANGULUM");
    skip_cards(&mut app);
    assert_eq!(app.world().resource::<CurrentLevel>().0, 3);
    assert_eq!(app.world().resource::<Score>().0, 0);
    assert_eq!(
        app.world().resource::<Lives>().0,
        crate::run::STARTING_LIVES
    );
    // Triangulum level 1 plays at its galaxy's first speed: 1.8 + 2 x 0.1.
    let speed = app.world().resource::<crate::ball::BallSpeed>().0;
    assert!((speed - 400.0 * 2.0).abs() < 1e-3, "{speed}");
}

#[test]
fn a_saved_checkpoint_survives_a_relaunch_and_start_begins_there() {
    let (mut app, _) = launch_saved(Some(r#"(galaxy: Some("Andromeda"))"#));
    assert_eq!(checkpoint(&app).as_deref(), Some("Andromeda"));
    assert_eq!(start(&mut app), "GALAXY 02 // ANDROMEDA");
    assert_eq!(app.world().resource::<CurrentLevel>().0, 2);
    assert_eq!(count::<With<Brick>>(&mut app), 1);
}

#[test]
fn going_back_through_earlier_galaxies_never_lowers_the_checkpoint() {
    let (mut app, store) = launch_saved(Some(r#"(galaxy: Some("Triangulum"))"#));
    // A run that starts at Triangulum and wins keeps it.
    start(&mut app);
    clear_level(&mut app);
    clear_level(&mut app);
    assert_eq!(
        app.world().get_resource::<GameOutcome>(),
        Some(&GameOutcome::Won)
    );
    assert_eq!(checkpoint(&app).as_deref(), Some("Triangulum"));
    assert_eq!(
        saved(&store),
        Some(r#"(galaxy: Some("Triangulum"))"#.into())
    );
}

#[test]
fn a_corrupt_or_unknown_save_starts_at_the_milky_way() {
    for save in ["not ron at all {", r#"(galaxy: Some("Whirlpool"))"#, "()"] {
        let (mut app, _) = launch_saved(Some(save));
        assert_eq!(start(&mut app), "GALAXY 01 // MILKY WAY", "{save}");
        assert_eq!(app.world().resource::<CurrentLevel>().0, 0, "{save}");
    }
}

#[test]
fn an_unreadable_store_starts_at_the_milky_way() {
    struct Broken;
    impl SaveBackend for Broken {
        fn read(&self) -> Result<Option<String>, String> {
            Err("disk on fire".into())
        }
        fn write(&self, _: &str) -> Result<(), String> {
            Err("disk on fire".into())
        }
    }
    let mut app = launch_with(|app| {
        app.insert_resource(ProgressStore(Box::new(Broken)))
            .insert_resource(campaign());
    });
    assert_eq!(start(&mut app), "GALAXY 01 // MILKY WAY");
    clear_level(&mut app);
    clear_level(&mut app);
    // The save fails (logged) but play goes on, and the checkpoint moved.
    assert_eq!(checkpoint(&app).as_deref(), Some("Andromeda"));
    assert_eq!(app_state(&app), AppState::InGame);
}

#[test]
fn reset_progress_asks_first_and_then_start_begins_at_the_milky_way() {
    let (mut app, store) = launch_saved(Some(r#"(galaxy: Some("Triangulum"))"#));
    press(&mut app, "Settings");
    app.update();
    assert!(button_labels(&mut app).contains(&"Reset progress".to_string()));

    // No keeps it.
    press(&mut app, "Reset progress");
    app.update();
    assert!(texts(&mut app).contains(&"Reset progress?".to_string()));
    assert_eq!(button_labels(&mut app), ["No", "Yes"]);
    assert_eq!(focused_label(&mut app), "No");
    press(&mut app, "No");
    app.update();
    assert_eq!(checkpoint(&app).as_deref(), Some("Triangulum"));
    assert!(button_labels(&mut app).contains(&"Reset progress".to_string()));

    // Yes resets and saves it.
    press(&mut app, "Reset progress");
    app.update();
    press(&mut app, "Yes");
    app.update();
    assert_eq!(checkpoint(&app), None);
    assert_eq!(saved(&store), Some("(galaxy:None)".into()));
    assert!(button_labels(&mut app).contains(&"Back".to_string()));

    press(&mut app, "Back");
    app.update();
    assert_eq!(start(&mut app), "GALAXY 01 // MILKY WAY");
    assert_eq!(count::<With<SectorCard>>(&mut app), 0);
    assert_eq!(play_state(&app), Some(PlayState::Playing));
}

#[test]
fn the_fallback_board_never_touches_the_checkpoint() {
    let app = app();
    assert_eq!(checkpoint(&app), None);
    assert_eq!(app.world().resource::<CurrentLevel>().0, 0);
}

#[test]
fn the_save_text_reads_back() {
    let checkpoint = Checkpoint {
        galaxy: Some("Large Magellanic Cloud".into()),
    };
    assert_eq!(parse_progress(&progress_text(&checkpoint)), Ok(checkpoint));
    assert_eq!(parse_progress("()"), Ok(Checkpoint::default()));
    assert!(parse_progress("(galaxy: 3)").is_err());
}
