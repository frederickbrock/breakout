use super::*;
use crate::ball::{Anchored, Ball};
use crate::bricks::grid::Brick;
use crate::bricks::BrickCell;
use crate::levels::parse_level;
use crate::levels::GalaxyDef;
use crate::menu::test_helpers::{press, texts};
use crate::paddle::{Paddle, PADDLE_WIDTH};
use crate::powerups::capsules::Capsule;
use crate::powerups::{test_spawn_power_up, PowerUp, PowerUpBrick, PowerUpCollected, PowerUpKind};
use crate::run::{GalaxyText, Lives, Score, SectorText, STARTING_LIVES};
use crate::test_support::*;
use avian2d::prelude::LinearVelocity;

fn level(text: &str) -> LevelDef {
    match parse_level(text) {
        Ok(def) => def,
        Err(e) => panic!("{e}"),
    }
}

/// Two one-brick levels with distinct layouts and speeds: a brick at (0,0)
/// at 300, then one at (0,1) at 600.
fn two_levels() -> Vec<LevelDef> {
    vec![
        level("name: First\nspeed_factor: 1.0\ngrid:\nC"),
        level("name: Second\nspeed_factor: 2.0\ngrid:\n.C"),
    ]
}

/// Serves if needed, breaks every brick, and lets the clear take effect.
fn clear(app: &mut App) {
    if count::<(With<Ball>, With<Anchored>)>(app) > 0 {
        tap(app, KeyCode::Space);
    }
    while let Some(&brick) = bricks(app).first() {
        hit(app, brick);
    }
    app.update();
    app.update();
}

/// Updates until play resumes; returns how many updates that took.
fn wait_out_card(app: &mut App) -> usize {
    for n in 1..=40 {
        app.update();
        if play_state(app) == Some(PlayState::Playing) {
            return n;
        }
    }
    panic!("the sector card never ended");
}

fn sector(app: &mut App) -> String {
    let world = app.world_mut();
    world
        .query_filtered::<&TextSpan, With<SectorText>>()
        .single(world)
        .expect("one sector span")
        .0
        .clone()
}

fn current(app: &App) -> usize {
    app.world().resource::<CurrentLevel>().0
}

fn cells(app: &mut App) -> Vec<BrickCell> {
    app.world_mut()
        .query_filtered::<&BrickCell, With<Brick>>()
        .iter(app.world())
        .copied()
        .collect()
}

fn elapsed(app: &App) -> f32 {
    app.world()
        .resource::<LevelTransition>()
        .timer
        .elapsed_secs()
}

/// The shipped campaign's galaxies, their levels read from `assets/levels/`
/// in manifest order.
fn shipped_campaign() -> CampaignLevels {
    let manifest = crate::levels::parse_campaign(include_str!("../../assets/levels/campaign.txt"));
    assert_eq!(manifest.issues, []);
    CampaignLevels(
        manifest
            .galaxies
            .iter()
            .map(|g| GalaxyDef {
                name: g.name.clone(),
                levels: g
                    .levels
                    .iter()
                    .map(|file| {
                        let path = format!("assets/levels/{file}");
                        level(
                            &std::fs::read_to_string(&path)
                                .unwrap_or_else(|e| panic!("{path}: {e}")),
                        )
                    })
                    .collect(),
            })
            .collect(),
    )
}

/// Two galaxies: Alpha (levels A1, A2) then Beta (B1), one brick each.
fn two_galaxies() -> CampaignLevels {
    CampaignLevels(vec![
        GalaxyDef {
            name: "Alpha".into(),
            levels: vec![level("name: A1\ngrid:\nC"), level("name: A2\ngrid:\n.C")],
        },
        GalaxyDef {
            name: "Beta Nebula".into(),
            levels: vec![level("name: B1\ngrid:\n..C")],
        },
    ])
}

fn galaxy_hud(app: &mut App) -> String {
    let world = app.world_mut();
    world
        .query_filtered::<&TextSpan, With<GalaxyText>>()
        .single(world)
        .expect("one galaxy span")
        .0
        .clone()
}

/// The text of the card on screen (exactly one).
fn card_text(app: &mut App) -> String {
    assert_eq!(count::<With<SectorCard>>(app), 1, "one card");
    let texts = texts(app);
    texts
        .iter()
        .find(|t| t.starts_with("GALAXY ") || t.starts_with("SECTOR "))
        .unwrap_or_else(|| panic!("no card text in {texts:?}"))
        .clone()
}

/// Updates until the card on screen changes; returns the new text, or
/// `None` once play resumes with no card.
fn next_card(app: &mut App) -> Option<String> {
    let before = card_text(app);
    for _ in 0..40 {
        app.update();
        if count::<With<SectorCard>>(app) == 0 {
            return None;
        }
        let now = card_text(app);
        if now != before {
            return Some(now);
        }
    }
    panic!("the card {before} never changed");
}

/// Like [`clear`], but every hit comes from above, so shield glass breaks
/// instead of deflecting (the random boards include shields).
fn clear_from_above(app: &mut App) {
    if count::<(With<Ball>, With<Anchored>)>(app) > 0 {
        tap(app, KeyCode::Space);
    }
    while let Some(&brick) = bricks(app).first() {
        hit_moving(app, brick, Vec2::new(0.0, -450.0));
    }
    app.update();
    app.update();
}

#[test]
fn the_shipped_campaign_plays_every_planet_galaxy_by_galaxy_and_wins() {
    let campaign = shipped_campaign();
    let names: Vec<&str> = campaign.0.iter().map(|g| g.name.as_str()).collect();
    assert_eq!(
        names,
        [
            "Milky Way",
            "Andromeda",
            "Triangulum",
            "Large Magellanic Cloud",
            "Sombrero"
        ]
    );
    assert!(campaign.0.iter().all(|g| g.levels.len() == 5));
    let order: Vec<(usize, usize, String, String)> = campaign
        .0
        .iter()
        .enumerate()
        .flat_map(|(g, galaxy)| {
            galaxy
                .levels
                .iter()
                .enumerate()
                .map(move |(k, def)| (g, k, galaxy.name.clone(), def.name.clone()))
        })
        .collect();
    let mut app = app_with_galaxies(campaign);
    for (next, (g, k, galaxy, planet)) in order.iter().enumerate().skip(1) {
        let sector = format!("SECTOR {:02} // {planet}", k + 1);
        clear_from_above(&mut app);
        assert_eq!(play_state(&app), Some(PlayState::LevelClear), "{sector}");
        if *k == 0 {
            let card = format!("GALAXY {:02} // {}", g + 1, galaxy.to_uppercase());
            assert_eq!(card_text(&mut app), card);
            assert_eq!(next_card(&mut app), Some(sector.clone()));
        } else {
            assert_eq!(card_text(&mut app), sector);
        }
        wait_out_card(&mut app);
        assert_eq!(current(&app), next);
        assert!(
            count::<With<Brick>>(&mut app) > 0,
            "{sector}: board spawned"
        );
    }
    clear_from_above(&mut app);
    assert_eq!(app_state(&app), AppState::GameOver);
    assert_eq!(
        app.world().get_resource::<GameOutcome>(),
        Some(&GameOutcome::Won)
    );
}

#[test]
fn clearing_a_level_shows_the_card_then_starts_the_next_and_the_last_wins() {
    let mut app = app_with_campaign(two_levels());
    assert_eq!(current(&app), 0);
    assert_eq!(sector(&mut app), "01");

    clear(&mut app);
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert!(physics_paused(&app));
    assert!(texts(&mut app).contains(&"SECTOR 02 // Second".to_string()));
    assert_eq!(count::<With<SectorCard>>(&mut app), 1);
    assert_eq!(count::<With<Brick>>(&mut app), 0);

    let updates = wait_out_card(&mut app);
    assert!((18..=22).contains(&updates), "{updates} updates");
    assert_eq!(current(&app), 1);
    assert_eq!(count::<With<SectorCard>>(&mut app), 0);
    assert_eq!(cells(&mut app), [BrickCell { row: 0, col: 1 }]);
    assert_eq!(count::<(With<Ball>, With<Anchored>)>(&mut app), 1);
    assert!(!physics_paused(&app));
    app.update();
    assert_eq!(sector(&mut app), "02");

    clear(&mut app);
    assert_eq!(app_state(&app), AppState::GameOver);
    assert_eq!(
        app.world().get_resource::<GameOutcome>(),
        Some(&GameOutcome::Won)
    );
    let texts = texts(&mut app);
    assert!(texts.contains(&"YOU WIN!".to_string()), "{texts:?}");
    assert!(texts.contains(&"Score: 20".to_string()), "{texts:?}");
}

#[test]
fn score_and_lives_carry_over_and_power_ups_and_speed_reset_per_level() {
    let mut app = app_with_campaign(two_levels());
    app.world_mut().resource_mut::<Lives>().0 = 2;
    app.world_mut().trigger(PowerUpCollected {
        kind: PowerUpKind::SuperSizer,
    });
    app.update();
    let paddle = paddle(&mut app);
    assert!(app.world().get::<Paddle>(paddle).unwrap().width > PADDLE_WIDTH);
    test_spawn_power_up(&mut app);
    assert_eq!(count::<With<PowerUp>>(&mut app), 1);

    clear(&mut app);
    assert_eq!(
        count::<With<PowerUp>>(&mut app),
        1,
        "frozen during the card"
    );
    wait_out_card(&mut app);
    app.update();
    assert_eq!(app.world().resource::<Score>().0, 10);
    assert_eq!(app.world().resource::<Lives>().0, 2);
    assert_eq!(count::<With<PowerUp>>(&mut app), 0);
    assert_eq!(
        app.world().get::<Paddle>(paddle).unwrap().width,
        PADDLE_WIDTH
    );
    assert_eq!(count::<With<Capsule>>(&mut app), 0);
    assert_eq!(app.world().resource::<BallSpeed>().0, 800.0);
    tap(&mut app, KeyCode::Space);
    let ball = ball(&mut app);
    let speed = app.world().get::<LinearVelocity>(ball).unwrap().0.length();
    assert!((speed - 800.0).abs() < 1e-2, "{speed}");
}

/// The served ball's measured speed.
fn served_speed(app: &mut App) -> f32 {
    tap(app, KeyCode::Space);
    let ball = ball(app);
    app.world().get::<LinearVelocity>(ball).unwrap().0.length()
}

#[test]
fn without_a_speed_factor_each_round_serves_faster() {
    let ramped = || vec![level("name: One\ngrid:\nC"), level("name: Two\ngrid:\n.C")];
    let mut app = app_with_campaign(ramped());
    // Round 1: 720.
    let speed = served_speed(&mut app);
    assert!((speed - 720.0).abs() < 7.2, "{speed}");

    clear(&mut app);
    wait_out_card(&mut app);
    // Round 2: 770, sizes untouched.
    let speed = served_speed(&mut app);
    assert!((speed - 770.0).abs() < 1e-2, "{speed}");
    let paddle = paddle(&mut app);
    assert_eq!(
        app.world().get::<Paddle>(paddle).unwrap().width,
        PADDLE_WIDTH
    );

    // Play again after a loss: back to round 1's speed.
    app.world_mut().resource_mut::<Lives>().0 = 1;
    move_ball_below_screen(&mut app);
    app.update();
    app.update();
    assert_eq!(app_state(&app), AppState::GameOver);
    press(&mut app, "Play again");
    app.update();
    skip_cards(&mut app);
    assert_eq!(current(&app), 0);
    let speed = served_speed(&mut app);
    assert!((speed - 720.0).abs() < 1e-2, "{speed}");
}

#[test]
fn the_next_levels_reactors_are_equipped() {
    let mut app = app_with_campaign(vec![level("grid:\nC"), level("name: Reactor\ngrid:\nP")]);
    clear(&mut app);
    wait_out_card(&mut app);
    assert_eq!(count::<With<PowerUpBrick>>(&mut app), 1);
}

/// A fresh run of [`two_levels`]: after its opening cards, level 1's
/// board, counters reset, no card.
fn assert_fresh_first_level(app: &mut App) {
    assert_eq!(app_state(app), AppState::InGame);
    skip_cards(app);
    assert_eq!(current(app), 0);
    assert_eq!(cells(app), [BrickCell { row: 0, col: 0 }]);
    assert_eq!(app.world().resource::<Score>().0, 0);
    assert_eq!(app.world().resource::<Lives>().0, STARTING_LIVES);
    assert_eq!(app.world().resource::<BallSpeed>().0, 400.0);
    assert_eq!(count::<With<SectorCard>>(app), 0);
    app.update();
    assert_eq!(sector(app), "01");
}

#[test]
fn game_over_on_level_two_and_play_again_restarts_at_level_one() {
    let mut app = app_with_campaign(two_levels());
    clear(&mut app);
    wait_out_card(&mut app);
    assert_eq!(current(&app), 1);
    app.world_mut().resource_mut::<Lives>().0 = 1;
    tap(&mut app, KeyCode::Space);
    move_ball_below_screen(&mut app);
    app.update();
    app.update();
    assert_eq!(app_state(&app), AppState::GameOver);
    assert_eq!(
        app.world().get_resource::<GameOutcome>(),
        Some(&GameOutcome::Lost)
    );
    assert!(texts(&mut app).contains(&"GAME OVER".to_string()));

    press(&mut app, "Play again");
    app.update();
    assert_fresh_first_level(&mut app);
}

#[test]
fn r_after_winning_restarts_at_level_one() {
    let mut app = app_with_campaign(two_levels());
    clear(&mut app);
    wait_out_card(&mut app);
    clear(&mut app);
    assert_eq!(
        app.world().get_resource::<GameOutcome>(),
        Some(&GameOutcome::Won)
    );
    tap(&mut app, KeyCode::KeyR);
    assert_fresh_first_level(&mut app);
}

#[test]
fn abandoning_a_run_mid_card_leaves_nothing_pending() {
    let mut app = app_with_campaign(two_levels());
    clear(&mut app);
    tap(&mut app, KeyCode::Escape);
    press(&mut app, "Main menu");
    assert_eq!(app_state(&app), AppState::MainMenu);
    press(&mut app, "Start");
    app.update();
    // The new run's own opening cards, then level 1.
    assert_eq!(card_text(&mut app), "GALAXY 01 // CAMPAIGN");
    skip_cards(&mut app);
    assert_eq!(play_state(&app), Some(PlayState::Playing));
    assert!(app.world().get_resource::<LevelTransition>().is_none());
    for _ in 0..30 {
        app.update();
    }
    assert_eq!(current(&app), 0);
    assert_eq!(cells(&mut app), [BrickCell { row: 0, col: 0 }]);
    assert_eq!(count::<With<SectorCard>>(&mut app), 0);
}

/// Clears level 1, pauses 5 updates into the card with `pause`, checks the
/// card's timer stays frozen, resumes with `resume`, and waits it out.
fn pause_during_card(pause: impl Fn(&mut App), resume: impl Fn(&mut App)) {
    let mut app = app_with_campaign(two_levels());
    clear(&mut app);
    for _ in 0..5 {
        app.update();
    }
    pause(&mut app);
    assert_eq!(play_state(&app), Some(PlayState::Paused));
    assert_eq!(count::<With<SectorCard>>(&mut app), 1);
    let frozen = elapsed(&app);
    assert!(frozen > 0.0 && frozen < SECTOR_CARD_SECS);
    for _ in 0..40 {
        app.update();
    }
    assert_eq!(play_state(&app), Some(PlayState::Paused));
    assert_eq!(elapsed(&app), frozen);
    assert_eq!(current(&app), 0);

    resume(&mut app);
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert!(physics_paused(&app));
    let left = ((SECTOR_CARD_SECS - elapsed(&app)) / 0.1).round() as usize;
    let updates = wait_out_card(&mut app);
    assert!(updates < 20, "{updates} updates");
    assert!(
        updates.abs_diff(left) <= 2,
        "{updates} updates, {left} left"
    );
    assert_eq!(current(&app), 1);
}

#[test]
fn pausing_during_the_card_freezes_its_timer() {
    pause_during_card(|app| tap(app, KeyCode::KeyP), |app| tap(app, KeyCode::KeyP));
}

#[test]
fn the_resume_button_returns_to_the_card() {
    pause_during_card(|app| tap(app, KeyCode::Escape), |app| press(app, "Resume"));
}

// ---- galaxies (sim-tce.2) ----

#[test]
fn a_run_opens_with_the_galaxy_card_then_sector_01_frozen() {
    let mut app = launch();
    app.insert_resource(two_galaxies());
    app.world_mut()
        .resource_mut::<NextState<AppState>>()
        .set(AppState::InGame);
    app.update();
    app.update();
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert!(physics_paused(&app));
    assert_eq!(card_text(&mut app), "GALAXY 01 // ALPHA");
    assert_eq!(cells(&mut app), [BrickCell { row: 0, col: 0 }], "board up");
    assert_eq!(next_card(&mut app).as_deref(), Some("SECTOR 01 // A1"));
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert_eq!(next_card(&mut app), None);
    app.update();
    assert_eq!(play_state(&app), Some(PlayState::Playing));
    assert!(!physics_paused(&app));
    assert_eq!(current(&app), 0);
    assert_eq!(
        cells(&mut app),
        [BrickCell { row: 0, col: 0 }],
        "not respawned"
    );
    assert_eq!(count::<(With<Ball>, With<Anchored>)>(&mut app), 1);
    app.update();
    assert_eq!(galaxy_hud(&mut app), "ALPHA");
    assert_eq!(sector(&mut app), "01");
}

#[test]
fn clearing_a_galaxys_last_level_shows_the_next_galaxy_card_then_its_sector_01() {
    let mut app = app_with_galaxies(two_galaxies());
    clear(&mut app);
    assert_eq!(card_text(&mut app), "SECTOR 02 // A2");
    wait_out_card(&mut app);
    app.update();
    assert_eq!(sector(&mut app), "02");
    assert_eq!(galaxy_hud(&mut app), "ALPHA");

    clear(&mut app);
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert_eq!(card_text(&mut app), "GALAXY 02 // BETA NEBULA");
    assert_eq!(count::<With<Brick>>(&mut app), 0);
    let galaxy_updates = 1
        + (0..40)
            .take_while(|_| {
                app.update();
                card_text(&mut app).starts_with("GALAXY")
            })
            .count();
    assert!((18..=22).contains(&galaxy_updates), "{galaxy_updates}");
    assert_eq!(card_text(&mut app), "SECTOR 01 // B1");
    assert_eq!(current(&app), 1, "level not started under the galaxy card");
    wait_out_card(&mut app);
    app.update();
    assert_eq!(current(&app), 2);
    assert_eq!(cells(&mut app), [BrickCell { row: 0, col: 2 }]);
    assert_eq!(sector(&mut app), "01");
    assert_eq!(galaxy_hud(&mut app), "BETA NEBULA");

    clear(&mut app);
    assert_eq!(app_state(&app), AppState::GameOver);
    assert_eq!(
        app.world().get_resource::<GameOutcome>(),
        Some(&GameOutcome::Won)
    );
}

#[test]
fn each_galaxy_restarts_the_speed_ramp_a_step_faster() {
    let mut app = app_with_galaxies(two_galaxies());
    // Alpha 1: 720, Alpha 2: 770, Beta 1: 760 (1.8 + 0.1).
    assert_eq!(app.world().resource::<BallSpeed>().0, 720.0);
    clear(&mut app);
    wait_out_card(&mut app);
    assert!((app.world().resource::<BallSpeed>().0 - 770.0).abs() < 1e-3);
    clear(&mut app);
    skip_cards(&mut app);
    assert!((app.world().resource::<BallSpeed>().0 - 760.0).abs() < 1e-3);
}

#[test]
fn pausing_during_the_galaxy_card_freezes_it() {
    let mut app = app_with_galaxies(two_galaxies());
    clear(&mut app);
    wait_out_card(&mut app);
    clear(&mut app);
    for _ in 0..5 {
        app.update();
    }
    tap(&mut app, KeyCode::KeyP);
    assert_eq!(play_state(&app), Some(PlayState::Paused));
    let frozen = elapsed(&app);
    for _ in 0..40 {
        app.update();
    }
    assert_eq!(elapsed(&app), frozen);
    assert_eq!(card_text(&mut app), "GALAXY 02 // BETA NEBULA");
    tap(&mut app, KeyCode::KeyP);
    assert_eq!(play_state(&app), Some(PlayState::LevelClear));
    assert_eq!(next_card(&mut app).as_deref(), Some("SECTOR 01 // B1"));
}

#[test]
fn the_fallback_board_starts_without_cards() {
    let mut app = app();
    assert_eq!(play_state(&app), Some(PlayState::Playing));
    assert_eq!(count::<With<SectorCard>>(&mut app), 0);
    app.update();
    assert_eq!(galaxy_hud(&mut app), "CAMPAIGN");
}
