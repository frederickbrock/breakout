use std::ops::RangeInclusive;

use super::sections::{self, Controls, NEXT_BOARD};
use crate::levels::LevelPos;
use crate::test_support::shipped_campaign;
use crate::tuning::{parse_tuning, tuning_file_text, Tuning};

/// Moves every control to a value different from the one it shows (the end
/// of its range, or the start if it's already there; bools flip; a choice
/// picks the last option, or the first if it's already there), and records
/// the labels, headings and choices it saw.
#[derive(Default)]
struct Nudge {
    labels: Vec<String>,
    headings: Vec<String>,
    choices: Vec<(String, Vec<String>)>,
}

impl Controls for Nudge {
    fn f32(&mut self, label: &str, value: &mut f32, range: RangeInclusive<f32>) {
        assert!(
            range.contains(value),
            "{label}: default {value} outside {range:?}"
        );
        *value = if *value == *range.end() {
            *range.start()
        } else {
            *range.end()
        };
        self.labels.push(label.into());
    }
    fn u32(&mut self, label: &str, value: &mut u32, range: RangeInclusive<u32>) {
        assert!(
            range.contains(value),
            "{label}: default {value} outside {range:?}"
        );
        *value = if *value == *range.end() {
            *range.start()
        } else {
            *range.end()
        };
        self.labels.push(label.into());
    }
    fn toggle(&mut self, label: &str, value: &mut bool) {
        *value = !*value;
        self.labels.push(label.into());
    }
    fn heading(&mut self, text: &str) {
        self.headings.push(text.into());
    }
    fn choice(&mut self, label: &str, value: &mut usize, options: &[String]) {
        assert!(
            *value < options.len(),
            "{label}: {value} outside {} options",
            options.len()
        );
        let last = options.len() - 1;
        *value = if *value == last { 0 } else { last };
        self.choices.push((label.into(), options.to_vec()));
    }
}

/// Shows every control and changes nothing.
struct Look;

impl Controls for Look {
    fn f32(&mut self, _: &str, _: &mut f32, _: RangeInclusive<f32>) {}
    fn u32(&mut self, _: &str, _: &mut u32, _: RangeInclusive<u32>) {}
    fn toggle(&mut self, _: &str, _: &mut bool) {}
    fn heading(&mut self, _: &str) {}
    fn choice(&mut self, label: &str, value: &mut usize, options: &[String]) {
        assert!(*value < options.len(), "{label}: {value} out of range");
    }
}

fn nudged() -> (Tuning, Nudge) {
    let mut t = Tuning::default();
    let mut nudge = Nudge::default();
    sections::bricks(&mut nudge, &mut t.bricks);
    sections::powerups(&mut nudge, &mut t.powerups);
    (t, nudge)
}

/// `(path, value)` for every leaf field of `tuning`'s saved text, e.g.
/// `("bricks.hits.ceramic", "1")`.
fn leaves(tuning: &Tuning) -> Vec<(String, String)> {
    let mut path: Vec<String> = Vec::new();
    let mut out = Vec::new();
    for line in tuning_file_text(tuning).lines().map(str::trim) {
        if line.starts_with("//") || line.is_empty() {
            continue;
        }
        if line.starts_with(')') {
            path.pop();
        } else if let Some(key) = line.strip_suffix(": (") {
            path.push(key.into());
        } else if let Some((key, value)) = line.split_once(": ") {
            let full = path
                .iter()
                .chain([&key.to_string()])
                .cloned()
                .collect::<Vec<_>>();
            out.push((full.join("."), value.trim_end_matches(',').to_string()));
        }
    }
    out
}

#[test]
fn every_bricks_and_power_ups_field_has_a_control() {
    let before = leaves(&Tuning::default());
    let (t, _) = nudged();
    let after = leaves(&t);
    assert_eq!(before.len(), after.len());
    let in_sections: Vec<_> = before
        .iter()
        .zip(&after)
        .filter(|((path, _), _)| path.starts_with("bricks.") || path.starts_with("powerups."))
        .collect();
    assert!(in_sections.len() >= 30, "{} fields", in_sections.len());
    for ((path, old), (_, new)) in in_sections {
        assert_ne!(old, new, "{path} has no control in the panel");
    }
    // The other sections are untouched.
    assert_eq!(t.ball, Tuning::default().ball);
    assert_eq!(t.paddle, Tuning::default().paddle);
}

#[test]
fn next_board_values_are_marked_and_live_ones_are_not() {
    let (_, nudge) = nudged();
    let marked = |s: &String| s.ends_with(NEXT_BOARD);
    for heading in ["Hits per class", "Random fill weights"] {
        assert!(
            nudge
                .headings
                .iter()
                .any(|h| h.starts_with(heading) && marked(h)),
            "{heading}: {:?}",
            nudge.headings
        );
    }
    assert!(nudge
        .labels
        .iter()
        .any(|l| l.starts_with("fallback board power-ups") && marked(l)));
    for live in [
        "regen heal (s)",
        "breach radius",
        "duration (s)",
        "drop chance (ordinary bricks)",
    ] {
        assert!(
            nudge.labels.iter().any(|l| l == live),
            "{live}: {:?}",
            nudge.labels
        );
    }
    for heading in ["Blasts", "Drops", "Super-Sizer"] {
        assert!(
            nudge.headings.iter().any(|h| h == heading),
            "{heading} unmarked"
        );
    }
}

#[test]
fn save_round_trips_every_edited_field() {
    let (t, _) = nudged();
    assert_ne!(t, Tuning::default());
    assert_eq!(parse_tuning(&tuning_file_text(&t)), Ok(t));
}

#[test]
fn the_jump_picker_lists_every_galaxy_and_its_planets() {
    let campaign = shipped_campaign();
    let galaxies: Vec<String> = campaign.0.iter().map(|g| g.name.clone()).collect();
    assert_eq!(
        galaxies,
        [
            "Milky Way",
            "Andromeda",
            "Triangulum",
            "Large Magellanic Cloud",
            "Sombrero"
        ]
    );
    let sombrero: Vec<String> = campaign.0[4]
        .levels
        .iter()
        .map(|l| l.name.clone())
        .collect();
    assert_eq!(sombrero.len(), 5);

    let mut nudge = Nudge::default();
    let mut pick = LevelPos::default();
    sections::jump_picker(&mut nudge, &campaign, &mut pick);
    assert_eq!(
        nudge.choices,
        [
            ("galaxy".to_string(), galaxies),
            ("planet".to_string(), sombrero)
        ]
    );
    assert_eq!(
        pick,
        LevelPos {
            galaxy: 4,
            level: 4
        }
    );

    // An out-of-range pick is clamped into the campaign.
    let mut pick = LevelPos {
        galaxy: 9,
        level: 9,
    };
    sections::jump_picker(&mut Look, &campaign, &mut pick);
    assert_eq!(
        pick,
        LevelPos {
            galaxy: 4,
            level: 4
        }
    );
}
