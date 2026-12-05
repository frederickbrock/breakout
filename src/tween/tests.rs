use super::*;
use crate::test_support::launch;

/// Counts `TweenDone` triggers.
#[derive(Resource, Default)]
struct Done(Vec<Entity>);

/// A headless app on the main menu with motion turned back on (the shared
/// test apps reduce it) and `TweenDone` recorded. Each update is 100 ms.
fn app_with_motion() -> App {
    let mut app = launch();
    app.insert_resource(ReducedMotion(false))
        .init_resource::<Done>()
        .add_observer(|on: On<TweenDone>, mut done: ResMut<Done>| done.0.push(on.entity));
    app
}

fn scale_tween(app: &mut App, ease: EaseFunction, millis: u64) -> Entity {
    app.world_mut()
        .spawn((
            UiTransform::IDENTITY,
            Tween::<NodeScale>::new(
                Vec2::ONE,
                Vec2::splat(2.0),
                ease,
                Duration::from_millis(millis),
            ),
        ))
        .id()
}

fn scale(app: &App, entity: Entity) -> Vec2 {
    app.world().get::<UiTransform>(entity).unwrap().scale
}

fn done(app: &App) -> &[Entity] {
    &app.world().resource::<Done>().0
}

#[test]
fn a_real_time_tween_runs_while_virtual_time_is_paused_and_finishes_once() {
    let mut app = app_with_motion();
    app.world_mut().resource_mut::<Time<Virtual>>().pause();
    let entity = scale_tween(&mut app, EaseFunction::Linear, 300);

    app.update();
    app.update();
    let mid = scale(&app, entity);
    assert!(mid.x > 1.0 && mid.x < 2.0, "mid-way: {mid}");
    assert!(done(&app).is_empty());

    app.update();
    assert_eq!(scale(&app, entity), Vec2::splat(2.0));
    assert!(app.world().get::<Tween<NodeScale>>(entity).is_none());
    assert_eq!(done(&app), [entity]);

    app.update();
    app.update();
    assert_eq!(done(&app), [entity], "TweenDone fires once");
}

#[test]
fn a_virtual_time_tween_waits_while_the_game_is_paused() {
    let mut app = app_with_motion();
    app.world_mut().resource_mut::<Time<Virtual>>().pause();
    let entity = app
        .world_mut()
        .spawn((
            UiTransform::IDENTITY,
            Tween::<NodeScale>::new(
                Vec2::ONE,
                Vec2::splat(2.0),
                EaseFunction::Linear,
                Duration::from_millis(200),
            )
            .on_virtual_time(),
        ))
        .id();

    for _ in 0..5 {
        app.update();
    }
    assert_eq!(scale(&app, entity), Vec2::ONE);
    assert!(done(&app).is_empty());

    app.world_mut().resource_mut::<Time<Virtual>>().unpause();
    for _ in 0..4 {
        app.update();
    }
    assert_eq!(scale(&app, entity), Vec2::splat(2.0));
    assert_eq!(done(&app), [entity]);
}

#[test]
fn a_back_out_scale_overshoots_then_lands_exactly_on_its_end() {
    let mut app = app_with_motion();
    let entity = scale_tween(&mut app, EaseFunction::BackOut, 1000);

    for _ in 0..5 {
        app.update();
    }
    let mid = scale(&app, entity);
    assert!(mid.x > 2.0, "BackOut overshoots past 2 mid-way, got {mid}");

    for _ in 0..5 {
        app.update();
    }
    assert_eq!(scale(&app, entity), Vec2::splat(2.0));
    assert_eq!(done(&app), [entity]);
}

#[test]
fn with_reduced_motion_a_new_tween_is_at_its_end_after_one_update() {
    let mut app = app_with_motion();
    app.insert_resource(ReducedMotion(true));
    let entity = scale_tween(&mut app, EaseFunction::BackOut, 5000);

    app.update();
    assert_eq!(scale(&app, entity), Vec2::splat(2.0));
    assert_eq!(done(&app), [entity]);
}

#[test]
fn colours_ease_in_srgba_and_end_exactly() {
    let mut app = app_with_motion();
    let (from, to) = (Srgba::BLACK, Srgba::rgb(1.0, 0.5, 0.0));
    let entity = app
        .world_mut()
        .spawn((
            TextColor(from.into()),
            BackgroundColor(from.into()),
            ImageNode::default(),
            Tween::<TextColour>::new(from, to, EaseFunction::Linear, Duration::from_millis(200)),
            Tween::<Background>::new(from, to, EaseFunction::Linear, Duration::from_millis(200)),
            Tween::<ImageAlpha>::new(1.0, 0.0, EaseFunction::Linear, Duration::from_millis(200)),
        ))
        .id();

    app.update();
    let text = app.world().get::<TextColor>(entity).unwrap().0.to_srgba();
    assert!((text.red - 0.5).abs() < 1e-4, "half-way red: {text:?}");

    app.update();
    let world = app.world();
    assert_eq!(world.get::<TextColor>(entity).unwrap().0, Color::from(to));
    assert_eq!(
        world.get::<BackgroundColor>(entity).unwrap().0,
        Color::from(to)
    );
    assert_eq!(world.get::<ImageNode>(entity).unwrap().color.alpha(), 0.0);
    assert_eq!(done(&app), [entity, entity, entity]);
}

#[test]
fn a_transform_tween_moves_rotates_and_scales() {
    let mut app = app_with_motion();
    let end = Transform::from_xyz(10.0, 20.0, 0.0)
        .with_rotation(Quat::from_rotation_z(1.0))
        .with_scale(Vec3::splat(3.0));
    let entity = app
        .world_mut()
        .spawn((
            Transform::IDENTITY,
            Tween::<TransformPose>::new(
                (Vec3::ZERO, Quat::IDENTITY, Vec3::ONE),
                (end.translation, end.rotation, end.scale),
                EaseFunction::CubicInOut,
                Duration::from_millis(300),
            ),
        ))
        .id();

    for _ in 0..3 {
        app.update();
    }
    assert_eq!(*app.world().get::<Transform>(entity).unwrap(), end);
}

#[test]
fn reduced_motion_labels() {
    assert_eq!(ReducedMotion(true).label(), "Reduce motion: On");
    assert_eq!(ReducedMotion(false).label(), "Reduce motion: Off");
}

#[test]
fn natively_motion_starts_on() {
    assert!(!prefers_reduced_motion());
}
