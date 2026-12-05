//! `TweenPlugin`: one-shot UI animations on bevy_math's easing curves, and
//! the [`ReducedMotion`] setting.
//!
//! Add a [`Tween<P>`] to an entity to animate one property `P` of it from a
//! start value to an end value along an [`EaseFunction`]. The properties are
//! [`NodeScale`] and [`NodeRotation`] (on `UiTransform`), [`TransformPose`]
//! (translation, rotation and scale of a `Transform`), [`TextColour`],
//! [`Background`] and [`ImageAlpha`]; each has its own [`animate`] system.
//! Colours ease in `Srgba`, because `Color` doesn't implement `Ease`.
//!
//! A tween runs on `Time<Real>`, so it keeps going on the pause menu, the
//! game-over screen and the SECTOR card; [`Tween::on_virtual_time`] opts into
//! `Time<Virtual>` (which pauses). When it finishes it sets the end value
//! exactly, removes itself and triggers [`TweenDone`] on the entity.
//!
//! [`ReducedMotion`] starts from the browser's `prefers-reduced-motion` on
//! the web and off natively; Settings toggles it for the session. While it's
//! on, every tween jumps straight to its end value on its first update (no
//! crossfade), and still fires [`TweenDone`].

use bevy::ecs::component::Mutable;
use bevy::prelude::*;
use std::marker::PhantomData;
use std::time::Duration;

pub struct TweenPlugin;

impl Plugin for TweenPlugin {
    fn build(&self, app: &mut App) {
        app.insert_resource(ReducedMotion(prefers_reduced_motion()))
            .add_systems(
                Update,
                (
                    animate::<NodeScale>,
                    animate::<NodeRotation>,
                    animate::<TransformPose>,
                    animate::<TextColour>,
                    animate::<Background>,
                    animate::<ImageAlpha>,
                ),
            );
    }
}

/// Whether the player wants motion turned down. Session-only.
#[derive(Resource, Debug, Clone, Copy, PartialEq, Eq)]
pub struct ReducedMotion(pub bool);

impl ReducedMotion {
    /// The Settings button's label for this value.
    pub fn label(self) -> &'static str {
        if self.0 {
            "Reduce motion: On"
        } else {
            "Reduce motion: Off"
        }
    }
}

/// Which clock a tween advances on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Clock {
    Real,
    Virtual,
}

/// A property of a component that a [`Tween`] can animate.
pub trait TweenProperty: Send + Sync + 'static {
    type Target: Component<Mutability = Mutable>;
    type Value: Ease + Clone + Send + Sync + 'static;
    fn set(target: &mut Self::Target, value: Self::Value);
}

/// Animates `P` from a start value to an end value. Removed when done.
#[derive(Component)]
pub struct Tween<P: TweenProperty> {
    curve: EasingCurve<P::Value>,
    end: P::Value,
    duration: Duration,
    elapsed: Duration,
    clock: Clock,
    _property: PhantomData<P>,
}

#[cfg_attr(
    not(test),
    expect(dead_code, reason = "used by the later UI slices (sim-3rd)")
)]
impl<P: TweenProperty> Tween<P> {
    /// A tween on `Time<Real>` from `start` to `end` over `duration`.
    pub fn new(start: P::Value, end: P::Value, ease: EaseFunction, duration: Duration) -> Self {
        Self {
            curve: EasingCurve::new(start, end.clone(), ease),
            end,
            duration,
            elapsed: Duration::ZERO,
            clock: Clock::Real,
            _property: PhantomData,
        }
    }

    /// Runs on `Time<Virtual>` instead, so it stops while the game is paused.
    pub fn on_virtual_time(mut self) -> Self {
        self.clock = Clock::Virtual;
        self
    }
}

/// Triggered on an entity when one of its tweens finishes.
#[derive(EntityEvent, Debug)]
pub struct TweenDone {
    pub entity: Entity,
}

/// Advances every `Tween<P>` and writes the eased value into its target.
pub fn animate<P: TweenProperty>(
    mut commands: Commands,
    (real, virt): (Res<Time<Real>>, Res<Time<Virtual>>),
    reduced: Res<ReducedMotion>,
    mut tweens: Query<(Entity, &mut Tween<P>, &mut P::Target)>,
) {
    for (entity, mut tween, mut target) in &mut tweens {
        let delta = match tween.clock {
            Clock::Real => real.delta(),
            Clock::Virtual => virt.delta(),
        };
        tween.elapsed = if reduced.0 {
            tween.duration
        } else {
            tween.elapsed + delta
        };
        if tween.elapsed >= tween.duration {
            P::set(&mut target, tween.end.clone());
            commands.entity(entity).try_remove::<Tween<P>>();
            commands.trigger(TweenDone { entity });
        } else {
            let t = tween.elapsed.as_secs_f32() / tween.duration.as_secs_f32();
            P::set(&mut target, tween.curve.sample_clamped(t));
        }
    }
}

/// `UiTransform::scale`.
pub struct NodeScale;
impl TweenProperty for NodeScale {
    type Target = UiTransform;
    type Value = Vec2;
    fn set(target: &mut UiTransform, value: Vec2) {
        target.scale = value;
    }
}

/// `UiTransform::rotation`.
pub struct NodeRotation;
impl TweenProperty for NodeRotation {
    type Target = UiTransform;
    type Value = Rot2;
    fn set(target: &mut UiTransform, value: Rot2) {
        target.rotation = value;
    }
}

/// A whole `Transform`, as (translation, rotation, scale).
pub struct TransformPose;
impl TweenProperty for TransformPose {
    type Target = Transform;
    type Value = (Vec3, Quat, Vec3);
    fn set(target: &mut Transform, (translation, rotation, scale): (Vec3, Quat, Vec3)) {
        *target = Transform {
            translation,
            rotation,
            scale,
        };
    }
}

/// `TextColor`, eased in `Srgba`.
pub struct TextColour;
impl TweenProperty for TextColour {
    type Target = TextColor;
    type Value = Srgba;
    fn set(target: &mut TextColor, value: Srgba) {
        target.0 = value.into();
    }
}

/// `BackgroundColor`, eased in `Srgba`.
pub struct Background;
impl TweenProperty for Background {
    type Target = BackgroundColor;
    type Value = Srgba;
    fn set(target: &mut BackgroundColor, value: Srgba) {
        target.0 = value.into();
    }
}

/// The alpha of an `ImageNode`'s tint.
pub struct ImageAlpha;
impl TweenProperty for ImageAlpha {
    type Target = ImageNode;
    type Value = f32;
    fn set(target: &mut ImageNode, value: f32) {
        target.color.set_alpha(value);
    }
}

/// The browser's `prefers-reduced-motion: reduce`, read once at startup.
#[cfg(target_arch = "wasm32")]
fn prefers_reduced_motion() -> bool {
    web_sys::window()
        .and_then(|window| {
            window
                .match_media("(prefers-reduced-motion: reduce)")
                .ok()
                .flatten()
        })
        .is_some_and(|query| query.matches())
}

/// Natively there is no OS preference to read; motion starts on.
#[cfg(not(target_arch = "wasm32"))]
fn prefers_reduced_motion() -> bool {
    false
}

#[cfg(test)]
mod tests;
