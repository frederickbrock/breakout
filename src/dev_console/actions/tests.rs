use super::*;
use crate::ball::{Anchored, Ball};
use crate::bricks::grid::{BrickHealth, BrickMaxHits, CarriesPowerUp};
use crate::bricks::{BrickCell, BrickClass};
use crate::campaign::LevelTransition;
use crate::levels::{parse_level, LevelDef};
use crate::menu::test_helpers::texts;
use crate::powerups::{PowerUp, PowerUpCollected};
use crate::progress::{Checkpoint, MemoryStore, ProgressStore};
use crate::run::Score;
use crate::test_support::*;

fn level(text: &str) -> LevelDef {
    parse_level(text).unwrap_or_else(|e| panic!("{e}"))
}

/// Two levels of two ceramic bricks each.
fn two_levels() -> Vec<LevelDef> {
    vec![
        level("name: First\ngrid:\nCC"),
        level("name: Second\ngrid:\n.CC"),
    ]
}

fn with_actions(mut app: App) -> App {
    app.add_plugins(DevActionsPlugin);
    app
}

fn act(app: &mut App, action: DevAction) {
    app.world_mut().trigger(action);
    app.update();
}

fn current_level(app: &App) -> usize {
    app.world().resource::<CurrentLevel>().0
}

fn outcome(app: &App) -> Option<GameOutcome> {
    app.world().get_resource::<GameOutcome>().copied()
}

#[test]
fn skip_level_moves_on_to_the_next_level_silently_then_wins_after_the_last() {
    let mut app = with_actions(app_with_campaign(two_levels()));
    assert_eq!(current_level(&app), 0);

    act(&mut app, DevAction::SkipLevel);
    assert_eq!(count::<With<Brick>>(&mut app), 0);
    assert_eq!(
        app.world().resource::<Score>().0,
        0,
        "no score for skipped bricks"
    );
    assert_eq!(count::<With<PowerUp>>(&mut app), 0, "no drops");
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));

    // A second skip while the cards are up does nothing.
    act(&mut app, DevAction::SkipLevel);
    skip_cards(&mut app);
    assert_eq!(current_level(&app), 1);
    assert_eq!(
        count::<With<Brick>>(&mut app),
        2,
        "the second level's board"
    );
    assert_eq!(app_state(&app), AppState::InGame);

    act(&mut app, DevAction::SkipLevel);
    app.update();
    assert_eq!(app_state(&app), AppState::GameOver);
    assert_eq!(outcome(&app), Some(GameOutcome::Won));
}

#[test]
fn win_and_lose_run_end_the_run_with_that_outcome() {
    for (action, expected) in [
        (DevAction::WinRun, GameOutcome::Won),
        (DevAction::LoseRun, GameOutcome::Lost),
    ] {
        let mut app = with_actions(app());
        act(&mut app, action);
        app.update();
        assert_eq!(app_state(&app), AppState::GameOver, "{action:?}");
        assert_eq!(outcome(&app), Some(expected), "{action:?}");
    }
}

#[test]
fn ending_the_run_from_the_main_menu_does_nothing() {
    let mut app = with_actions(launch());
    act(&mut app, DevAction::WinRun);
    app.update();
    assert_eq!(app_state(&app), AppState::MainMenu);
}

#[test]
fn a_spawned_super_sizer_falls_onto_the_paddle_and_applies() {
    let mut app = with_actions(app());
    #[derive(Resource, Default)]
    struct Collected(Vec<PowerUpKind>);
    app.init_resource::<Collected>()
        .add_observer(|on: On<PowerUpCollected>, mut c: ResMut<Collected>| c.0.push(on.kind));
    let width = |app: &mut App| {
        let paddle = paddle(app);
        app.world().get::<Paddle>(paddle).unwrap().width
    };
    let before = width(&mut app);

    act(&mut app, DevAction::SpawnPowerUp(PowerUpKind::SuperSizer));
    assert_eq!(count::<With<PowerUp>>(&mut app), 1);
    for _ in 0..60 {
        if count::<With<PowerUp>>(&mut app) == 0 {
            break;
        }
        app.update();
    }
    assert_eq!(
        count::<With<PowerUp>>(&mut app),
        0,
        "the paddle collected it"
    );
    assert_eq!(
        app.world().resource::<Collected>().0,
        [PowerUpKind::SuperSizer]
    );
    app.update();
    assert!(width(&mut app) > before, "Super-Sizer widened the paddle");
}

#[test]
fn with_infinite_lives_losing_the_ball_five_times_keeps_the_run_going() {
    let mut app = with_actions(app());
    act(&mut app, DevAction::SetLives(1));
    act(&mut app, DevAction::InfiniteLives(true));
    for _ in 0..5 {
        tap(&mut app, KeyCode::Space);
        move_ball_below_screen(&mut app);
        app.update();
        app.update();
        assert_eq!(app_state(&app), AppState::InGame);
        assert_eq!(
            count::<(With<Ball>, With<Anchored>)>(&mut app),
            1,
            "back on the paddle"
        );
    }
    assert_eq!(app.world().resource::<Lives>().0, 1);

    // Off again: the next lost ball ends the run (one life left).
    act(&mut app, DevAction::InfiniteLives(false));
    tap(&mut app, KeyCode::Space);
    move_ball_below_screen(&mut app);
    app.update();
    app.update();
    assert_eq!(app_state(&app), AppState::GameOver);
}

#[test]
fn set_lives_keeps_at_least_one() {
    let mut app = with_actions(app());
    act(&mut app, DevAction::SetLives(7));
    assert_eq!(app.world().resource::<Lives>().0, 7);
    act(&mut app, DevAction::SetLives(0));
    assert_eq!(app.world().resource::<Lives>().0, 1);
}

#[test]
fn the_hud_shows_inf_for_infinite_lives() {
    assert_eq!(crate::run::lives_label(3, false), "3");
    assert_eq!(crate::run::lives_label(3, true), "INF");
}

#[test]
fn rebuild_board_uses_the_current_tuning_and_keeps_the_score() {
    let mut app = with_actions(app_with_level(level("name: One\ngrid:\nCCC\nCCC")));
    let brick = brick_of(&mut app, BrickClass::Ceramic);
    tap(&mut app, KeyCode::Space);
    hit(&mut app, brick);
    app.update();
    let score = app.world().resource::<Score>().0;
    assert!(score > 0);

    app.world_mut().resource_mut::<Tuning>().bricks.hits.ceramic = 5;
    act(&mut app, DevAction::RebuildBoard);
    app.update();

    let hits: Vec<u8> = app
        .world_mut()
        .query_filtered::<&BrickMaxHits, With<Brick>>()
        .iter(app.world())
        .map(|h| h.0)
        .collect();
    assert_eq!(hits, [5; 6], "a full new board at the new hits");
    assert_eq!(app.world().resource::<Score>().0, score);
    assert_eq!(
        count::<(With<Ball>, With<Anchored>)>(&mut app),
        1,
        "the ball is back on the paddle"
    );
}

/// A run of the shipped campaign past its opening cards, saving to a memory
/// store the test keeps.
fn shipped_run() -> (App, MemoryStore) {
    let store = MemoryStore::default();
    let backend = store.clone();
    let mut app = with_actions(launch_with(move |app| {
        app.insert_resource(ProgressStore(Box::new(backend)))
            .insert_resource(shipped_campaign());
    }));
    app.world_mut()
        .resource_mut::<NextState<AppState>>()
        .set(AppState::InGame);
    app.update();
    skip_cards(&mut app);
    (app, store)
}

/// The GALAXY / SECTOR card texts on screen now.
fn card_texts(app: &mut App) -> Vec<String> {
    texts(app)
        .into_iter()
        .filter(|t| t.contains(" // "))
        .collect()
}

/// Every distinct card shown from now until play resumes, in order.
fn cards_until_play(app: &mut App) -> Vec<String> {
    let mut seen: Vec<String> = Vec::new();
    for _ in 0..=100 {
        for text in card_texts(app) {
            if seen.last() != Some(&text) {
                seen.push(text);
            }
        }
        if app.world().get_resource::<LevelTransition>().is_none()
            && play_state(app) == Some(PlayState::Playing)
        {
            return seen;
        }
        app.update();
    }
    panic!("the cards never ended");
}

/// The cells of the bricks on the board, sorted.
fn board_cells(app: &mut App) -> Vec<(usize, usize)> {
    let mut cells: Vec<(usize, usize)> = app
        .world_mut()
        .query_filtered::<&BrickCell, With<Brick>>()
        .iter(app.world())
        .map(|c| (c.row, c.col))
        .collect();
    cells.sort_unstable();
    cells
}

/// The non-empty cells of `def`'s grid, sorted.
fn grid_cells(def: &LevelDef) -> Vec<(usize, usize)> {
    let mut cells: Vec<(usize, usize)> = def
        .grid
        .iter()
        .enumerate()
        .flat_map(|(row, cols)| {
            cols.iter()
                .enumerate()
                .filter(|(_, cell)| cell.is_some())
                .map(move |(col, _)| (row, col))
        })
        .collect();
    cells.sort_unstable();
    cells
}

fn place(app: &App) -> LevelPos {
    app.world().resource::<CurrentPlace>().pos
}

fn checkpoint(app: &App) -> Checkpoint {
    app.world().resource::<Checkpoint>().clone()
}

fn saved(store: &MemoryStore) -> Option<String> {
    store.0.lock().unwrap().clone()
}

fn ball_speed(app: &App) -> f32 {
    app.world().resource::<BallSpeed>().0
}

#[test]
fn jump_to_another_galaxy_shows_its_galaxy_card_and_keeps_score_and_lives() {
    let campaign = shipped_campaign();
    let target = &campaign.0[3].levels[1];
    let (mut app, store) = shipped_run();
    assert_eq!(current_level(&app), 0);
    let start_speed = ball_speed(&app);

    // Earn some score without breaking anything (a titanium brick that
    // survives a hit and carries no power-up, so nothing drops).
    let brick = app
        .world_mut()
        .query_filtered::<(Entity, &BrickClass, &BrickHealth), (With<Brick>, Without<CarriesPowerUp>)>()
        .iter(app.world())
        .find(|(_, class, health)| **class == BrickClass::Titanium && health.0 > 1)
        .map(|(e, _, _)| e)
        .expect("Mercury has titanium bricks");
    tap(&mut app, KeyCode::Space);
    hit_moving(&mut app, brick, Vec2::new(0.0, -400.0));
    app.update();
    let score = app.world().resource::<Score>().0;
    assert!(score > 0);
    act(&mut app, DevAction::SetLives(7));

    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 3,
            level: 1,
        },
    );
    assert_eq!(count::<With<Brick>>(&mut app), 0, "the board is cleared");
    assert_eq!(count::<With<PowerUp>>(&mut app), 0, "no drops");
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert_eq!(app.world().resource::<Score>().0, score, "no score");

    assert_eq!(
        cards_until_play(&mut app),
        [
            "GALAXY 04 // LARGE MAGELLANIC CLOUD".to_string(),
            format!("SECTOR 02 // {}", target.name),
        ]
    );
    assert_eq!(target.name, "Rime");
    assert_eq!(current_level(&app), 16);
    assert_eq!(
        place(&app),
        LevelPos {
            galaxy: 3,
            level: 1
        }
    );
    assert_eq!(board_cells(&mut app), grid_cells(target), "Rime's board");

    let tuning = app.world().resource::<Tuning>().clone();
    let expected = tuning.ball.speed_per_factor
        * crate::ball::speed_factor(
            LevelPos {
                galaxy: 3,
                level: 1,
            },
            &tuning.ball,
        );
    assert!(
        (ball_speed(&app) - expected).abs() < 1e-3,
        "{} != {expected}",
        ball_speed(&app)
    );
    assert!(
        (ball_speed(&app) - start_speed).abs() > 1.0,
        "faster than MW1"
    );

    assert_eq!(app.world().resource::<Score>().0, score);
    assert_eq!(app.world().resource::<Lives>().0, 7);
    assert_eq!(
        count::<(With<Ball>, With<Anchored>)>(&mut app),
        1,
        "the ball is on the paddle"
    );
    assert_eq!(checkpoint(&app), Checkpoint::default());
    assert_eq!(saved(&store), None);
}

#[test]
fn jump_inside_the_galaxy_shows_only_the_sector_card() {
    let campaign = shipped_campaign();
    let milky_way = &campaign.0[0].levels;
    let (mut app, _store) = shipped_run();

    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 0,
            level: 2,
        },
    );
    assert_eq!(
        cards_until_play(&mut app),
        [format!("SECTOR 03 // {}", milky_way[2].name)]
    );
    assert_eq!(current_level(&app), 2);
    assert_eq!(board_cells(&mut app), grid_cells(&milky_way[2]));

    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 0,
            level: 0,
        },
    );
    assert_eq!(
        cards_until_play(&mut app),
        [format!("SECTOR 01 // {}", milky_way[0].name)]
    );
    assert_eq!(current_level(&app), 0);
    assert_eq!(board_cells(&mut app), grid_cells(&milky_way[0]));
}

#[test]
fn dev_jump_skip_and_rebuild_never_move_the_checkpoint() {
    let (mut app, store) = shipped_run();

    // Into Andromeda's first level by a jump.
    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 1,
            level: 0,
        },
    );
    skip_cards(&mut app);
    assert_eq!(current_level(&app), 5);
    assert_eq!(checkpoint(&app), Checkpoint::default());
    assert_eq!(saved(&store), None);

    // Into Triangulum's first level by skipping Andromeda's last.
    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 1,
            level: 4,
        },
    );
    skip_cards(&mut app);
    act(&mut app, DevAction::SkipLevel);
    skip_cards(&mut app);
    assert_eq!(current_level(&app), 10);
    assert_eq!(
        place(&app),
        LevelPos {
            galaxy: 2,
            level: 0
        }
    );
    assert_eq!(checkpoint(&app), Checkpoint::default());
    assert_eq!(saved(&store), None);

    // Rebuilding a galaxy's first level.
    act(&mut app, DevAction::RebuildBoard);
    app.update();
    assert_eq!(current_level(&app), 10);
    assert_eq!(checkpoint(&app), Checkpoint::default());
    assert_eq!(saved(&store), None);
}

#[test]
fn jump_from_the_sector_card_replaces_it() {
    let campaign = shipped_campaign();
    let target = &campaign.0[2].levels[3];
    let (mut app, _store) = shipped_run();

    act(&mut app, DevAction::SkipLevel);
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert_eq!(
        card_texts(&mut app),
        [format!("SECTOR 02 // {}", campaign.0[0].levels[1].name)]
    );

    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 2,
            level: 3,
        },
    );
    assert_eq!(count::<With<SectorCard>>(&mut app), 1, "one card up");
    assert_eq!(
        cards_until_play(&mut app),
        [
            "GALAXY 03 // TRIANGULUM".to_string(),
            format!("SECTOR 04 // {}", target.name),
        ]
    );
    assert_eq!(current_level(&app), 13);
    assert_eq!(
        place(&app),
        LevelPos {
            galaxy: 2,
            level: 3
        }
    );
    assert_eq!(board_cells(&mut app), grid_cells(target));
}

#[test]
fn a_jump_does_nothing_when_paused_off_campaign_or_out_of_range() {
    let (mut app, _store) = shipped_run();
    let board = board_cells(&mut app);

    tap(&mut app, KeyCode::KeyP);
    assert_eq!(play_state(&app), Some(PlayState::Paused));
    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 1,
            level: 0,
        },
    );
    assert_eq!(play_state(&app), Some(PlayState::Paused));
    assert!(app.world().get_resource::<LevelTransition>().is_none());
    assert_eq!(current_level(&app), 0);
    assert_eq!(board_cells(&mut app), board);
    tap(&mut app, KeyCode::KeyP);
    assert_eq!(play_state(&app), Some(PlayState::Playing));

    for (galaxy, level) in [(9, 0), (0, 9)] {
        act(&mut app, DevAction::JumpTo { galaxy, level });
        assert_eq!(
            play_state(&app),
            Some(PlayState::Playing),
            "{galaxy},{level}"
        );
        assert!(app.world().get_resource::<LevelTransition>().is_none());
        assert_eq!(current_level(&app), 0);
        assert_eq!(board_cells(&mut app), board);
    }

    // The built-in fallback board (no campaign): nothing to jump to.
    let mut app = with_actions(crate::test_support::app());
    let board = board_cells(&mut app);
    act(
        &mut app,
        DevAction::JumpTo {
            galaxy: 0,
            level: 0,
        },
    );
    assert_eq!(play_state(&app), Some(PlayState::Playing));
    assert!(app.world().get_resource::<LevelTransition>().is_none());
    assert_eq!(current_level(&app), 0);
    assert_eq!(board_cells(&mut app), board);
}
