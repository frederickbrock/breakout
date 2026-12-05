use super::*;
use crate::ball::{Anchored, Ball};
use crate::bricks::grid::BrickMaxHits;
use crate::bricks::BrickClass;
use crate::levels::{parse_level, LevelDef};
use crate::powerups::{PowerUp, PowerUpCollected};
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
