//! Where the config lives — a line-for-line port of `src/shakefree_paths.py`.
//!
//! This is the one piece of the Rust daemon that *must* agree with the Python
//! one exactly, rather than merely behave equivalently. `config.json` is only
//! tuning, but `pid` is the single-instance guard: the two daemons bow out to
//! each other because they read the same pidfile (see README.md). Two roots
//! means two pidfiles means both daemons grabbing the mouse and each emitting a
//! virtual one, i.e. a pointer that moves twice as far as the hand does.
//!
//! `tests/test_paths.py` asks both implementations for their answer under the
//! same set of environments (`--config-dir`) and fails if they ever differ. If
//! you change the rule here, change it there, and let that test prove it.
//!
//! The rule, in order of preference:
//!
//!   1. `$SHAKEFREE_MOUSE_CONFIG_DIR`             (explicit, honoured verbatim)
//!   2. `$XDG_CONFIG_HOME`, if inside the real home
//!   3. the running compositor's own `XDG_CONFIG_HOME`, from /proc/<pid>/environ
//!   4. `<real home>/.config`
//!
//! Why not just `$XDG_CONFIG_HOME`: Jan's Hyprland session sets it to
//! `/home/jan/.config-ii`, so config under `~/.config` is invisible to it
//! (JAN-78) — and an agent run sets *both* `HOME` and `XDG_CONFIG_HOME` into a
//! /tmp sandbox that is deleted when the run ends, so neither can be trusted as
//! given. A candidate outside the home from the passwd database is refused.

use std::ffi::{CStr, OsString};
use std::os::unix::ffi::OsStringExt;
use std::path::{Component, Path, PathBuf};

pub const APP: &str = "shakefree-mouse";

/// Honoured verbatim, including outside the home, because the resolver
/// deliberately refuses to be told where to write by the environment — so there
/// has to be one explicit way to say it on purpose. The benchmark harness and
/// `make check` both point the daemons at a throwaway tree. Setting it also
/// disables migration (see [`migrate`]).
pub const OVERRIDE_ENV: &str = "SHAKEFREE_MOUSE_CONFIG_DIR";

/// Compositors whose environment represents "the desktop session".
pub const SESSION_PROCESSES: &[&str] = &[
    "Hyprland",
    "sway",
    "river",
    "niri",
    "labwc",
    "wayfire",
    "cosmic-comp",
    "kwin_wayland",
    "gnome-shell",
    "plasmashell",
];

/// The user's home from the passwd database, not from `$HOME`.
///
/// `$HOME` is not reliable: launched from an agent it points into a /tmp sandbox
/// that is deleted when the run ends. Mirrors Python's
/// `pwd.getpwuid(os.getuid()).pw_dir`, including its fallback to `$HOME` when
/// the lookup fails.
pub fn real_home() -> PathBuf {
    // getpwuid is not thread-safe in general, but this is called before any
    // thread is spawned and the result is used immediately.
    let pw = unsafe { libc::getpwuid(libc::getuid()) };
    if !pw.is_null() {
        let dir = unsafe { (*pw).pw_dir };
        if !dir.is_null() {
            let bytes = unsafe { CStr::from_ptr(dir) }.to_bytes().to_vec();
            if !bytes.is_empty() {
                return PathBuf::from(OsString::from_vec(bytes));
            }
        }
    }
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

/// One variable out of a process's environment block.
fn proc_environ(pid: i32, name: &str) -> Option<String> {
    let raw = std::fs::read(format!("/proc/{pid}/environ")).ok()?;
    let prefix = format!("{name}=").into_bytes();
    raw.split(|b| *b == 0)
        .find(|entry| entry.starts_with(&prefix))
        .map(|entry| String::from_utf8_lossy(&entry[prefix.len()..]).into_owned())
}

/// Path components with empty and "." dropped — `/a//b/./c` -> `[a, b, c]`.
///
/// `Path::components()` does that collapsing already, but it also yields
/// `RootDir` and would yield `ParentDir` for "..", so this flattens it to the
/// same `Vec<String>` Python's `_components` produces. Going through strings is
/// the point: it is what makes the two implementations comparable at all.
fn components(path: &Path) -> Vec<String> {
    path.components()
        .filter_map(|c| match c {
            Component::Normal(s) => Some(s.to_string_lossy().into_owned()),
            Component::ParentDir => Some("..".to_string()),
            _ => None,
        })
        .collect()
}

/// The candidate, normalised, if it is an absolute path strictly inside the real
/// home; otherwise `None`.
///
/// Compares *components*, not strings, and not `starts_with` on the raw paths:
/// `/home/jan/` and `/home/jan` are one byte apart but the same directory, and
/// `/home/jan/../root` passes `Path::starts_with` here while Python's
/// `commonpath` rejects it. ".." anywhere is refused outright rather than
/// resolved — nothing legitimate sets XDG_CONFIG_HOME that way, and refusing is
/// the one behaviour both languages can agree on exactly.
fn usable(candidate: Option<&str>, home: &Path) -> Option<PathBuf> {
    let candidate = candidate?;
    if candidate.is_empty() || !Path::new(candidate).is_absolute() {
        return None;
    }
    let parts = components(Path::new(candidate));
    if parts.iter().any(|p| p == "..") {
        return None;
    }
    let home_parts = components(home);
    if parts.len() <= home_parts.len() || parts[..home_parts.len()] != home_parts[..] {
        return None;
    }
    let mut out = PathBuf::from("/");
    for p in &parts {
        out.push(p);
    }
    Some(out)
}

/// Candidate session compositors, lowest pid first.
///
/// The sort is not cosmetic: the Python resolver walks /proc too and `readdir`
/// order differs between the two. With one compositor running they agree either
/// way, but "they happen to agree on this machine" is not the guarantee a shared
/// pidfile needs.
fn session_pids() -> Vec<i32> {
    let mut pids = Vec::new();
    let Ok(entries) = std::fs::read_dir("/proc") else {
        return pids;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        let Ok(pid) = name.parse::<i32>() else {
            continue;
        };
        let Ok(comm) = std::fs::read_to_string(format!("/proc/{pid}/comm")) else {
            continue;
        };
        if SESSION_PROCESSES.contains(&comm.trim()) {
            pids.push(pid);
        }
    }
    pids.sort_unstable();
    pids
}

/// The config root the user's desktop session reads, and where that came from.
pub fn session_config_home() -> (PathBuf, String) {
    let home = real_home();

    let env = std::env::var("XDG_CONFIG_HOME").ok();
    if let Some(path) = usable(env.as_deref(), &home) {
        return (path, "$XDG_CONFIG_HOME".to_string());
    }

    let default = home.join(".config");
    for pid in session_pids() {
        if proc_environ(pid, "HOME").map(PathBuf::from).as_deref() != Some(home.as_path()) {
            continue; // a compositor somebody started inside a sandbox
        }
        let env = proc_environ(pid, "XDG_CONFIG_HOME");
        let comm = std::fs::read_to_string(format!("/proc/{pid}/comm"))
            .map(|s| s.trim().to_string())
            .ok()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "session".to_string());
        // A compositor that does not usefully set it is telling us the session
        // uses the default. Either way, stop at the first real session: a second
        // one would be a different answer for the same question.
        return match usable(env.as_deref(), &home) {
            Some(path) => (path, format!("the {comm} session (pid {pid})")),
            None => (
                default,
                format!("XDG default ({comm} pid {pid} does not set XDG_CONFIG_HOME usefully)"),
            ),
        };
    }

    (default, "XDG default (no session found)".to_string())
}

/// The app's own config root, and where it came from.
pub fn resolve() -> (PathBuf, String) {
    if let Some(over) = std::env::var_os(OVERRIDE_ENV).filter(|v| !v.is_empty()) {
        return (PathBuf::from(over), format!("${OVERRIDE_ENV}"));
    }
    let (base, source) = session_config_home();
    (base.join(APP), source)
}

pub fn config_dir() -> PathBuf {
    resolve().0
}

/// Where every version before this one kept its config, unconditionally.
pub fn legacy_config_dir() -> PathBuf {
    real_home().join(".config").join(APP)
}

fn is_override() -> bool {
    std::env::var_os(OVERRIDE_ENV).is_some_and(|v| !v.is_empty())
}

fn same(a: &Path, b: &Path) -> bool {
    match (std::fs::canonicalize(a), std::fs::canonicalize(b)) {
        (Ok(a), Ok(b)) => a == b,
        _ => false,
    }
}

/// Move the config dir out of `~/.config` into the session's root, once.
/// Returns human-readable notes (empty when there was nothing to do).
///
/// Never migrates when `$SHAKEFREE_MOUSE_CONFIG_DIR` is set. The override points
/// at throwaway trees (the bench harness, `make check`, the tests), and moving
/// Jan's live config into one of those would destroy it on cleanup. It is also
/// the only way the resolved root can be outside the home at all, so this guard
/// is what keeps the move inside it.
pub fn migrate() -> Vec<String> {
    if is_override() {
        return Vec::new();
    }
    migrate_between(&legacy_config_dir(), &config_dir())
}

/// The move itself, with both ends named. Called by [`migrate`] with the real
/// roots, and by the unit tests with throwaway ones.
///
/// `config.json`, `gui.json` and `pid` must arrive together: a window in which
/// the tuning is in one root and the pidfile in the other is a window in which
/// two daemons each think they are the only one. So the move is a single
/// `rename(2)` of the directory, which is atomic and takes the contents with it.
/// Two processes racing to migrate is therefore safe — one wins and the other
/// finds nothing left to move.
pub fn migrate_between(old: &Path, new: &Path) -> Vec<String> {
    let (old, new) = (old.to_path_buf(), new.to_path_buf());
    let mut notes = Vec::new();

    if old == new {
        return notes;
    }
    // symlink_metadata, not exists(): a dangling symlink is still something to
    // clear out of the way.
    if std::fs::symlink_metadata(&old).is_err() {
        return notes;
    }

    let old_is_link = std::fs::symlink_metadata(&old)
        .map(|m| m.file_type().is_symlink())
        .unwrap_or(false);
    let new_meta = std::fs::symlink_metadata(&new);

    // Jan's stopgap for this bug is a symlink between the two roots. Replacing
    // it with the real directory is the point of the migration, so a symlinked
    // path on either side is not "already done".
    if old_is_link && new_meta.is_ok() && same(&old, &new) {
        let target = std::fs::canonicalize(&new).unwrap_or_else(|_| new.clone());
        if std::fs::remove_file(&old).is_ok() {
            notes.push(format!(
                "removed the stopgap symlink {} -> {}",
                old.display(),
                target.display()
            ));
        }
        return notes;
    }

    if new_meta
        .as_ref()
        .map(|m| m.file_type().is_symlink())
        .unwrap_or(false)
    {
        let target = std::fs::canonicalize(&new).unwrap_or_else(|_| new.clone());
        if same(&new, &old) {
            let _ = std::fs::remove_file(&new);
            notes.push(format!(
                "removed the stopgap symlink {} -> {}",
                new.display(),
                target.display()
            ));
        } else {
            notes.push(format!(
                "{} is a symlink to {} — leaving it alone",
                new.display(),
                target.display()
            ));
            return notes;
        }
    }

    if std::fs::symlink_metadata(&new).is_ok() {
        // remove_dir only succeeds on an empty directory, which is exactly the
        // "nothing of Jan's here" test.
        if std::fs::remove_dir(&new).is_err() {
            notes.push(format!(
                "kept the config already in {} ({} left in place)",
                new.display(),
                old.display()
            ));
            return notes;
        }
    }

    if let Some(parent) = new.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    match std::fs::rename(&old, &new) {
        Ok(()) => notes.push(format!(
            "moved your settings: {} -> {}",
            old.display(),
            new.display()
        )),
        Err(e) => notes.push(format!(
            "could NOT move {} -> {}: {e}",
            old.display(),
            new.display()
        )),
    }
    notes
}

// ---------------------------------------------------------------- tests

/// The Python side of this rule is tested by `tests/test_paths.py`, which also
/// compares the two implementations' answers end to end via `--config-dir`. What
/// these cover is the half of the port that comparison cannot reach: `usable()`
/// with a home that is not this machine's, and the migration's branches, which
/// `migrate()` will only ever take once on a real box.
#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::sync::atomic::{AtomicU32, Ordering};

    static NEXT: AtomicU32 = AtomicU32::new(0);

    /// A throwaway directory. No tempfile dependency for a handful of tests.
    fn work(label: &str) -> PathBuf {
        let n = NEXT.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!(
            "sfm-paths-{}-{label}-{n}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn tree(root: &Path) -> PathBuf {
        std::fs::create_dir_all(root).unwrap();
        for name in ["config.json", "gui.json", "pid"] {
            std::fs::write(root.join(name), name).unwrap();
        }
        root.to_path_buf()
    }

    fn contents(root: &Path) -> Vec<String> {
        let Ok(entries) = std::fs::read_dir(root) else {
            return Vec::new();
        };
        let mut names: Vec<String> = entries
            .flatten()
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }

    /// The same table as `tests/test_paths.py`'s real-home guard group, so a
    /// change on one side shows up as a failure on both.
    #[test]
    fn usable_matches_the_python_table() {
        let home = Path::new("/home/jan");
        let cases: &[(&str, Option<&str>)] = &[
            ("/home/jan/.config-ii", Some("/home/jan/.config-ii")),
            ("/home/jan/.config-ii/", Some("/home/jan/.config-ii")),
            ("//home/jan//.config-ii", Some("/home/jan/.config-ii")),
            ("/home/jan/./.config-ii", Some("/home/jan/.config-ii")),
            ("/home/jan/a/b/c", Some("/home/jan/a/b/c")),
            ("/home/jan", None),           // the home itself
            ("/home/jan/", None),
            ("/home/janet/.config", None), // a sibling, not a child
            ("/home/jan/../root/x", None), // an escape
            ("/tmp/paperclip-ai-xyz/config", None), // the agent sandbox
            ("relative/path", None),
            ("", None),
        ];
        for (candidate, want) in cases {
            let got = usable(Some(candidate), home);
            assert_eq!(
                got.as_deref(),
                want.map(Path::new),
                "usable({candidate:?})"
            );
        }
        assert_eq!(usable(None, home), None);
    }

    #[test]
    fn all_three_files_move_together() {
        let root = work("ordinary");
        let old = tree(&root.join("old"));
        let new = root.join("new/shakefree-mouse");
        let notes = migrate_between(&old, &new);
        assert_eq!(contents(&new), ["config.json", "gui.json", "pid"], "{notes:?}");
        assert!(!old.exists());
        // idempotent: a second run has nothing to do
        assert!(migrate_between(&old, &new).is_empty());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn config_already_in_the_new_root_wins() {
        let root = work("occupied");
        let old = tree(&root.join("old"));
        let new = root.join("new/shakefree-mouse");
        std::fs::create_dir_all(&new).unwrap();
        std::fs::write(new.join("config.json"), "theirs").unwrap();
        let notes = migrate_between(&old, &new);
        assert_eq!(contents(&new), ["config.json"]);
        assert_eq!(contents(&old), ["config.json", "gui.json", "pid"]);
        assert!(notes.iter().any(|n| n.contains("kept the config")), "{notes:?}");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn an_empty_new_root_is_replaced() {
        let root = work("empty");
        let old = tree(&root.join("old"));
        let new = root.join("new/shakefree-mouse");
        std::fs::create_dir_all(&new).unwrap();
        migrate_between(&old, &new);
        assert_eq!(contents(&new), ["config.json", "gui.json", "pid"]);
        let _ = std::fs::remove_dir_all(&root);
    }

    /// Jan's stopgap for this bug is a symlink between the two roots. Replacing
    /// it with the real directory is the point of the migration, so a symlinked
    /// destination is not "already done".
    #[test]
    fn the_stopgap_symlink_is_replaced() {
        let root = work("stopgap");
        let old = tree(&root.join("old"));
        let new = root.join("new/shakefree-mouse");
        std::fs::create_dir_all(root.join("new")).unwrap();
        symlink(&old, &new).unwrap();
        let notes = migrate_between(&old, &new);
        assert!(std::fs::symlink_metadata(&new).unwrap().file_type().is_dir(), "{notes:?}");
        assert_eq!(contents(&new), ["config.json", "gui.json", "pid"]);
        assert!(!old.exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_link_from_the_old_path_is_just_removed() {
        let root = work("reverse-stopgap");
        let new = tree(&root.join("new/shakefree-mouse"));
        let old = root.join("old");
        symlink(&new, &old).unwrap();
        let notes = migrate_between(&old, &new);
        assert!(std::fs::symlink_metadata(&old).is_err(), "{notes:?}");
        assert_eq!(contents(&new), ["config.json", "gui.json", "pid"]);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn an_unrelated_symlink_is_left_alone() {
        let root = work("unrelated");
        let elsewhere = tree(&root.join("elsewhere"));
        let new = root.join("new/shakefree-mouse");
        std::fs::create_dir_all(root.join("new")).unwrap();
        symlink(&elsewhere, &new).unwrap();
        let old = tree(&root.join("old"));
        let notes = migrate_between(&old, &new);
        assert!(std::fs::symlink_metadata(&new).unwrap().file_type().is_symlink());
        assert_eq!(contents(&old), ["config.json", "gui.json", "pid"]);
        assert!(notes.iter().any(|n| n.contains("leaving it alone")), "{notes:?}");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn nothing_to_migrate() {
        let root = work("nothing");
        assert!(migrate_between(&root.join("missing"), &root.join("new")).is_empty());
        let same = tree(&root.join("same"));
        assert!(migrate_between(&same, &same).is_empty());
        assert_eq!(contents(&same), ["config.json", "gui.json", "pid"]);
        let _ = std::fs::remove_dir_all(&root);
    }
}
