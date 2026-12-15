//! The add-on's full suite and screenshot baselines must use the same declared release.
use std::fs;
use std::path::Path;

const CI: &str = include_str!("../../../.github/workflows/ci.yml");
const STORE: &str = include_str!("../../../.github/workflows/screenshot_store.yml");

fn job<'a>(workflow: &'a str, name: &str) -> Vec<&'a str> {
    let header = format!("  {name}:");
    let mut lines = workflow.lines();
    assert!(lines.any(|line| line == header), "missing job {name}");
    lines
        .take_while(|line| line.is_empty() || line.starts_with("    "))
        .map(str::trim)
        .collect()
}

fn requirements<'a>(lines: &[&'a str]) -> &'a str {
    lines
        .iter()
        .find_map(|line| line.strip_prefix("python -m pip install -r "))
        .expect("job must install the pinned Anki requirements")
}

#[test]
fn runtime_matches_screenshots() {
    let runtime = job(CI, "desktop");
    let file = requirements(&runtime);
    assert_eq!(requirements(&job(CI, "screenshots")), file);
    assert_eq!(requirements(&job(STORE, "store")), file);
    let release = file
        .strip_prefix("tests/requirements-anki-")
        .and_then(|name| name.strip_suffix(".txt"))
        .expect("expected a versioned requirements file");
    assert!(runtime.contains(&format!("name: Desktop (Anki {release})").as_str()));

    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let contents = fs::read_to_string(root.join(file)).unwrap();
    assert!(
        contents
            .lines()
            .any(|line| line == format!("aqt[qt]=={release}"))
    );
}

#[test]
fn minimum_uses_release_sources() {
    let legacy = job(CI, "desktop-compat");
    assert!(legacy.contains(&"name: Desktop (Anki 24.11)"));
    assert!(legacy.contains(&"run: python -m unittest discover -s tests -p anki_24_11_api.py -v"));
    let installs: Vec<_> = legacy
        .iter()
        .filter(|line| line.contains("pip install"))
        .copied()
        .collect();
    assert_eq!(
        installs,
        ["run: python -m pip install -r tests/requirements-timezone.txt"]
    );
}

#[test]
fn desktop_jobs_share_timezone_data() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let runtime = job(CI, "desktop");
    let dependencies = fs::read_to_string(root.join(requirements(&runtime))).unwrap();
    assert!(
        dependencies
            .lines()
            .any(|line| line == "-r requirements-timezone.txt")
    );
    let timezone = fs::read_to_string(root.join("tests/requirements-timezone.txt")).unwrap();
    let version = timezone.trim().strip_prefix("tzdata==").unwrap();
    assert!(
        version.split('.').all(|part| part.parse::<u32>().is_ok()),
        "the minimum job should install only the pinned time zone data"
    );
    for lines in [runtime, job(CI, "desktop-compat")] {
        assert!(lines.contains(&r#"PYTHONTZPATH: """#));
    }
}

#[test]
fn minimum_runs_addon_on_python_39() {
    let legacy = job(CI, "desktop-compat");
    let python = legacy
        .iter()
        .rposition(|line| line.starts_with("python-version:"))
        .expect("the minimum job must select Python");
    assert_eq!(legacy[python], "python-version: '3.9'");
    assert!(legacy[python..].contains(&"run: python tests/without_anki.py -v"));
}

#[test]
fn heatmap_jobs_stage_shared_rules() {
    for (workflow, name, first_use) in [
        (CI, "desktop-compat", "python tests/without_anki.py"),
        (CI, "desktop", "python -m unittest discover"),
        (CI, "screenshots", "python tests/draw_screenshots.py"),
        (STORE, "store", "python tests/draw_screenshots.py"),
    ] {
        let steps = job(workflow, name);
        let use_at = steps
            .iter()
            .position(|line| line.contains(first_use))
            .unwrap();
        assert!(
            steps[..use_at].iter().any(|line| {
                line.trim_start_matches("run: ").starts_with("cargo run ")
                    && line.ends_with(" -- rules")
            }),
            "{name} needs the signed rules before {first_use}"
        );
    }
}

#[test]
fn renderer_uses_the_exact_base() {
    let steps = job(CI, "screenshots");
    let position = |line: &str| steps.iter().position(|step| *step == line).expect(line);
    let download = position("- name: Download the screenshot baseline");
    let choose = position("- name: Compare the screenshot renderer pins");
    let redraw = position("- name: Redraw the base with the installed renderer");
    let compare = position("- name: Compare the screenshots with the baseline");
    assert!(download < choose && choose < redraw && redraw < compare);
    assert!(steps[choose..redraw].contains(&"BASE: ${{ steps.baseline.outputs.base }}"));
    assert!(steps[redraw..compare].contains(&"if: steps.renderer.outputs.changed == 'true'"));
    assert!(steps[redraw..compare].contains(&r#"git worktree add --detach "$source" "$BASE""#));
    assert!(steps[compare..].contains(&"- name: Keep both renderer baselines"));
}

#[cfg(target_os = "linux")]
#[test]
fn renderer_pin_changes() {
    use std::process::Command;

    // Run CI's selection step on two real commits. A filename or a lint pin
    // can change without changing the Anki and Qt that drew the baseline.
    let steps = job(CI, "screenshots");
    let select = steps
        .iter()
        .skip_while(|line| **line != "- name: Compare the screenshot renderer pins");
    let script = select
        .skip_while(|line| **line != "run: |")
        .skip(1)
        .take_while(|line| !line.starts_with("- "))
        .copied()
        .collect::<Vec<_>>()
        .join("\n");
    let dir = tempfile::tempdir().unwrap();
    fs::write(dir.path().join("select.sh"), script).unwrap();
    let cases = r#"set -euo pipefail
git init -q
git config user.name Test
git config user.email test@example.invalid
mkdir -p .github/workflows tests
store() {
    printf '      python -m pip install -r tests/requirements-anki-%s.txt\n' "$1" > .github/workflows/screenshot_store.yml
    printf 'aqt[qt]==%s\npyflakes==%s\n' "$2" "$3" > "tests/requirements-anki-$1.txt"
    git add tests .github
    git commit -qm snapshot
}
export GITHUB_OUTPUT="$PWD/selection" SOURCE=run
store 1.0 1.0 1
BASE=$(git rev-parse HEAD)
export BASE
store 2.0 '1.0  # unchanged renderer' 2
: > "$GITHUB_OUTPUT"
bash select.sh
test ! -s "$GITHUB_OUTPUT"
store 2.0 2.0 2
bash select.sh
grep -Fx changed=true "$GITHUB_OUTPUT"
printf '\nPyQt6==6.10.0\n' >> tests/requirements-anki-2.0.txt
BASE=$(git rev-parse HEAD)
git commit -qam qt
: > "$GITHUB_OUTPUT"
bash select.sh
grep -Fx changed=true "$GITHUB_OUTPUT"
"#;
    let result = Command::new("bash")
        .args(["-c", cases])
        .current_dir(dir.path())
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
}
