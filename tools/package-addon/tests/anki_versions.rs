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
    assert!(legacy.iter().all(|line| !line.contains("pip install")));
}
